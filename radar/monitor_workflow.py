"""Radar work queue, archival, atomic word editing and durable manual scan jobs."""
import asyncio
import json
import datetime as dt
from aiohttp import web
from pyrogram.errors import FloodWait
from .chat_monitor import ChatMonitor, terms, category
from .db import now
from .monitor_intent import classify

class RadarMonitor(ChatMonitor):
    def __init__(self,db,pool):
        super().__init__(db,pool)
        migrations={
          'monitor_hits':{'status':"TEXT NOT NULL DEFAULT 'new'",'archived_at':'INTEGER NOT NULL DEFAULT 0','active_since':'INTEGER NOT NULL DEFAULT 0','note':"TEXT NOT NULL DEFAULT ''",'manual_written_at':'INTEGER NOT NULL DEFAULT 0'},
          'monitor_chats':{'cooldown_until':'INTEGER NOT NULL DEFAULT 0'}}
        for table,fields in migrations.items():
            columns={r[1] for r in db.conn.execute('PRAGMA table_info('+table+')')}
            for name,kind in fields.items():
                if name not in columns:db.conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {kind}')
        db.conn.execute('UPDATE monitor_hits SET active_since=created_at WHERE active_since=0')
        db.conn.execute("UPDATE monitor_chats SET cooldown_until=next_check WHERE error LIKE 'Telegram: ожидание %' AND cooldown_until=0")
        db.conn.executescript('''CREATE TABLE IF NOT EXISTS monitor_runs(
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
            requested_at INTEGER NOT NULL, started_at INTEGER, finished_at INTEGER,
            pending TEXT NOT NULL, total INTEGER NOT NULL, checked INTEGER NOT NULL DEFAULT 0,
            messages INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0,
            errors INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');''')
        self.reconcile_index=0
        self.reconcile_next={}
        db.conn.execute("INSERT OR IGNORE INTO settings VALUES ('monitor_archive_days','7')")
        db.conn.commit()

    def archive_expired(self):
        cutoff=now()-int(self.db.get('monitor_archive_days'))*86400
        self.db.conn.execute('UPDATE monitor_hits SET active_since=created_at WHERE active_since=0')
        self.db.conn.execute('UPDATE monitor_hits SET archived_at=? WHERE duplicate_of IS NULL AND archived_at=0 AND active_since<=?',(now(),cutoff))
        self.db.conn.commit()

    async def state(self,request):
        self.archive_expired()
        # Preserve original settings response; replace the old limited feed below.
        response=await super().state(request)
        data=json.loads(response.text)
        data['hits']=[dict(r) for r in self.db.conn.execute('SELECT * FROM monitor_hits WHERE duplicate_of IS NULL AND archived_at=0 ORDER BY created_at DESC,id DESC LIMIT 500')]
        data['archive']=[dict(r) for r in self.db.conn.execute('SELECT * FROM monitor_hits WHERE duplicate_of IS NULL AND archived_at>0 ORDER BY archived_at DESC,id DESC LIMIT 500')]
        for hit in data['hits']+data['archive']:
            hit['intent']=classify(hit['body'])
            hit['delivery']=[dict(r) for r in self.db.conn.execute('SELECT status,error FROM monitor_delivery WHERE hit_id=?',(hit['id'],))]
        data['archive_days']=int(self.db.get('monitor_archive_days'))
        data['counts']={r['status']:r['n'] for r in self.db.conn.execute('SELECT status,COUNT(*) n FROM monitor_hits WHERE duplicate_of IS NULL AND archived_at=0 GROUP BY status')}
        data['archive_count']=self.db.conn.execute('SELECT COUNT(*) FROM monitor_hits WHERE duplicate_of IS NULL AND archived_at>0').fetchone()[0]
        data['runs']=[dict(r) for r in self.db.conn.execute('SELECT id,kind,status,requested_at,started_at,finished_at,total,checked,messages,hits,errors,error FROM monitor_runs ORDER BY id DESC LIMIT 50')]
        return web.json_response(data)

    async def word(self,request):
        data=await request.json()
        if data.get('kind') not in ('triggers','stops') or data.get('action') not in ('add','remove'):raise ValueError()
        value=terms([data['term']])[0]
        kind=category(data.get('category','end_users'))
        key='monitor_'+data['kind']
        if data['kind']=='triggers' and kind=='realtors':key='monitor_triggers_realtors'
        current=json.loads(self.db.get(key))
        if data['action']=='add':
            if value not in current:current.append(value)
            current=terms(current)
        else:current=[s for s in current if s!=value]
        self.db.set(key,json.dumps(current,ensure_ascii=False))
        return web.json_response({'ok':True})

    async def hit(self,request):
        data=await request.json();hid=int(data['id']);action=data['action']
        row=self.db.conn.execute('SELECT * FROM monitor_hits WHERE id=?',(hid,)).fetchone()
        if not row:raise web.HTTPNotFound()
        if row['duplicate_of']:return web.json_response({'error':'Это повтор. Откройте основную карточку.'},status=409)
        if action=='status':
            status=data['status']
            if status not in ('new','planned','written','irrelevant'):raise ValueError()
            self.db.conn.execute('UPDATE monitor_hits SET status=?,manual_written_at=? WHERE id=?',(status,now() if status=='written' else 0,hid))
        elif action=='archive':self.db.conn.execute('UPDATE monitor_hits SET archived_at=? WHERE id=?',(now(),hid))
        elif action=='restore':self.db.conn.execute('UPDATE monitor_hits SET archived_at=0,active_since=? WHERE id=?',(now(),hid))
        elif action=='note':
            note=data['note']
            if not isinstance(note,str) or len(note)>4000:raise ValueError()
            self.db.conn.execute('UPDATE monitor_hits SET note=? WHERE id=?',(note,hid))
        else:raise ValueError()
        self.db.conn.commit();return web.json_response({'ok':True})

    async def retention(self,request):
        days=int((await request.json())['days'])
        if not 1<=days<=365:raise ValueError()
        self.db.set('monitor_archive_days',days);self.archive_expired()
        return web.json_response({'ok':True})

    async def block(self,request):
        # Parent mutates only the author's block entry. Existing cards remain in
        # history, but blocked authors are removed from the active work queue.
        response=await super().block(request)
        data=await request.json()
        if not data.get('remove'):
            key=str(data['key']).strip().lower()
            self.db.conn.execute("UPDATE monitor_hits SET archived_at=?,status='irrelevant' WHERE duplicate_of IS NULL AND archived_at=0 AND (author_key=? OR lower('@'||username)=?)",(now(),key,key))
            self.db.conn.commit()
        return response

    def create_run(self,kind,chats):
        return self.db.conn.execute('INSERT INTO monitor_runs(kind,requested_at,pending,total) VALUES (?,?,?,?)',(kind,now(),json.dumps([r['chat_id'] for r in chats]),len(chats))).lastrowid

    async def request_run(self,request):
        async with self.lock:
            active=self.db.conn.execute("SELECT id FROM monitor_runs WHERE status IN ('queued','running') LIMIT 1").fetchone()
            if active:return web.json_response({'ok':True,'id':active['id'],'message':'Проходка уже выполняется.'})
            chats=self.db.conn.execute('SELECT * FROM monitor_chats WHERE enabled=1').fetchall()
            if not chats:return web.json_response({'error':'Добавьте и включите хотя бы одну группу.'},status=400)
            rid=self.create_run('manual',chats);self.db.conn.commit()
        return web.json_response({'ok':True,'id':rid,'message':'Внеочередная проходка поставлена в очередь.'})

    async def tick(self):
        self.archive_expired()
        async with self.lock:
            job=self.db.conn.execute("SELECT * FROM monitor_runs WHERE status IN ('queued','running') ORDER BY id LIMIT 1").fetchone()
            if job and job['kind']=='scheduled' and self.db.get('monitor_enabled')!='1':
                self.db.conn.execute("UPDATE monitor_runs SET status='cancelled',finished_at=?,error='Расписание выключено' WHERE id=?",(now(),job['id']));self.db.conn.commit();job=None
            if not job and self.db.get('monitor_enabled')=='1':
                chats=self.db.conn.execute('SELECT * FROM monitor_chats WHERE enabled=1 AND next_check<=? AND cooldown_until<=? ORDER BY next_check LIMIT 10',(now(),now())).fetchall()
                if chats:
                    rid=self.create_run('scheduled',chats);self.db.conn.commit()
                    job=self.db.conn.execute('SELECT * FROM monitor_runs WHERE id=?',(rid,)).fetchone()
            if not job:return False
            self.db.conn.execute("UPDATE monitor_runs SET status='running',started_at=COALESCE(started_at,?) WHERE id=?",(now(),job['id']));self.db.conn.commit()
            pending=json.loads(job['pending']);remaining=list(pending)
            for cid in pending:
                chat=self.db.conn.execute('SELECT * FROM monitor_chats WHERE chat_id=?',(cid,)).fetchone()
                checked=messages=hits=errors=0;error=''
                if not chat or not chat['enabled']:
                    remaining.remove(cid);error='Группа удалена или выключена';errors=1
                elif chat['cooldown_until']>now():
                    remaining.remove(cid);errors=1;error='Пауза Telegram до '+str(chat['cooldown_until'])
                else:
                    try:
                        before=self.db.conn.execute('SELECT COUNT(*) FROM monitor_hits WHERE duplicate_of IS NULL').fetchone()[0]
                        # Count messages returned without altering the parent's atomic cursor rules.
                        client=self.pool.clients.get(chat['account_id'])
                        if not client:raise RuntimeError('ACCOUNT_OFFLINE')
                        # Do not monkeypatch a live client shared with other features.
                        messages=await asyncio.wait_for(self.scan(chat),timeout=90)
                        after=self.db.conn.execute('SELECT COUNT(*) FROM monitor_hits WHERE duplicate_of IS NULL').fetchone()[0]
                        hits=after-before
                        updated=self.db.conn.execute('SELECT * FROM monitor_chats WHERE chat_id=?',(cid,)).fetchone()
                        if updated['scan_offset']==0:remaining.remove(cid);checked=1
                    except FloodWait as exc:
                        self.db.conn.rollback();wait=max(1,int(exc.value));errors=1
                        error='Telegram: ожидание '+str(wait)+' секунд'
                        self.db.conn.execute('UPDATE monitor_chats SET cooldown_until=?,next_check=?,error=? WHERE account_id=?',(now()+wait,now()+wait,error,chat['account_id']))
                        remaining.remove(cid)
                    except asyncio.CancelledError:raise
                    except Exception as exc:
                        self.db.conn.rollback();errors=1;error='Проверка не выполнена: '+type(exc).__name__
                        self.db.conn.execute('UPDATE monitor_chats SET next_check=?,error=? WHERE chat_id=?',(now()+600,error,cid));remaining.remove(cid)
                self.db.conn.execute('UPDATE monitor_runs SET pending=?,checked=checked+?,messages=messages+?,hits=hits+?,errors=errors+?,error=CASE WHEN ?!="" THEN ? ELSE error END WHERE id=?',(json.dumps(remaining),checked,messages,hits,errors,error,error,job['id']))
                self.db.conn.commit()
                await asyncio.sleep(.2)
            if not remaining:
                self.db.conn.execute("UPDATE monitor_runs SET status=CASE WHEN errors>0 THEN 'partial' ELSE 'success' END,finished_at=? WHERE id=?",(now(),job['id']));self.db.conn.commit()
            return job['kind']=='manual'

    async def run(self):
        import logging
        while True:
            try:
                manual=await self.tick()
                if manual or self.db.get('monitor_enabled')=='1':await self.deliver()
            except asyncio.CancelledError:raise
            except Exception:logging.getLogger(__name__).error('Radar cycle failed; private details withheld')
            await asyncio.sleep(15)
