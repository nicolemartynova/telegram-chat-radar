"""Read-only group monitoring, durable cursors and a separate notification outbox."""
import asyncio
import datetime as dt
import html
import json
import logging
import os
import re
import unicodedata
from aiohttp import web, ClientSession, ClientTimeout
from pyrogram.errors import FloodWait
from .db import now
from .monitor_intent import classify, explicit_buyer_request
from .monitor_dedupe import setup as setup_dedupe, assign as dedupe_hit
from .config import TZ

log = logging.getLogger(__name__)
SCHEMA = '''
CREATE TABLE IF NOT EXISTS monitor_chats(
 chat_id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, title TEXT NOT NULL,
 username TEXT, enabled INTEGER NOT NULL DEFAULT 1, added_at INTEGER NOT NULL,
 cursor INTEGER NOT NULL DEFAULT 0, scan_offset INTEGER NOT NULL DEFAULT 0,
 scan_top INTEGER NOT NULL DEFAULT 0, last_check INTEGER, next_check INTEGER NOT NULL DEFAULT 0,
 error TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS monitor_blocks(key TEXT PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS monitor_hits(
 id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
 author_key TEXT, author_name TEXT, username TEXT, chat_title TEXT, chat_url TEXT,
 author_url TEXT, message_url TEXT, message_date INTEGER, body TEXT, terms TEXT,
 created_at INTEGER, UNIQUE(chat_id,message_id));
CREATE TABLE IF NOT EXISTS monitor_delivery(
 hit_id INTEGER NOT NULL, recipient TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 next_at INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(hit_id,recipient));
'''

CATEGORIES = {'end_users':'Конечники','realtors':'Риелторы'}

def category(value='end_users'):
    if value not in CATEGORIES: raise ValueError('Неизвестный тип чата')
    return value

def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().replace('ё','е').split())

def matches(text, triggers, stops):
    text = normalize(text)
    def contains(term):
        return re.search(r'(?<!\w)' + re.escape(normalize(term)) + r'(?!\w)', text) is not None
    if any(contains(s) for s in stops):
        return []
    return [s for s in triggers if contains(s)]

def terms(value):
    if not isinstance(value,list) or len(value)>300:
        raise ValueError()
    result=[]
    for term in value:
        if not isinstance(term,str) or not 1<=len(term.strip())<=100:
            raise ValueError()
        term=normalize(term)
        if term not in result: result.append(term)
    return result

def username(value):
    return value if value and re.fullmatch(r'[A-Za-z0-9_]{1,64}',value) else None

def chat_link(cid, handle):
    if username(handle): return 'https://t.me/'+handle
    if str(cid).startswith('-100'): return 'https://t.me/c/'+str(cid)[4:]
    return ''

def notification(hit):
    def link(label,url):
        return f'<a href="{html.escape(url,quote=True)}">{html.escape(label)}</a>' if url else html.escape(label)
    stamp=dt.datetime.fromtimestamp(hit['message_date'],TZ).strftime('%d.%m.%Y %H:%M')
    return ('🔎 <b>Совпадение в чате</b>\n'
        +'Тип чата: '+CATEGORIES.get(dict(hit).get('category','end_users'),'Конечники')+'\n'
        +'Тип сообщения: '+{'buyer_request':'Запрос покупателя','offer':'Предложение о продаже','other':'Прочее / не определено'}[classify(hit['body'])]+'\n'
        +link(hit['author_name'],hit['author_url'])
        +(' · @'+html.escape(hit['username']) if hit['username'] else '')
        +'\nЧат: '+link(hit['chat_title'],hit['chat_url'])
        +'\n'+stamp+' · '+str(TZ)+'\nТриггеры: '+html.escape(hit['terms'][:300])
        +'\n\n'+html.escape(hit['body'][:1600])
        +('…' if len(hit['body'])>1600 else '')
        +'\n\n'+link('Открыть исходное сообщение',hit['message_url']))

class ChatMonitor:
    def __init__(self,db,pool):
        self.db,self.pool=db,pool
        db.conn.executescript(SCHEMA)
        setup_dedupe(db.conn)
        db.conn.execute('CREATE TABLE IF NOT EXISTS monitor_notify_pauses(category TEXT NOT NULL,kind TEXT NOT NULL,rule_key TEXT NOT NULL,PRIMARY KEY(category,kind,rule_key))')
        db.conn.execute("CREATE TABLE IF NOT EXISTS monitor_compounds(id INTEGER PRIMARY KEY,category TEXT NOT NULL,name TEXT NOT NULL,groups_json TEXT NOT NULL)")
        for table in ('monitor_chats','monitor_hits'):
            if 'category' not in {r[1] for r in db.conn.execute('PRAGMA table_info('+table+')')}:
                db.conn.execute("ALTER TABLE "+table+" ADD COLUMN category TEXT NOT NULL DEFAULT 'end_users'")
        db.conn.execute("INSERT OR IGNORE INTO settings VALUES ('monitor_triggers_realtors','[]')")
        for k,v in {'monitor_enabled':'0','monitor_interval':'10','monitor_triggers':'[]','monitor_stops':'[]'}.items():
            db.conn.execute('INSERT OR IGNORE INTO settings VALUES (?,?)',(k,v))
        # An interrupted Bot API request may have succeeded: do not resend blindly.
        db.conn.execute("UPDATE monitor_delivery SET status='uncertain',error='Отправка прервана; проверьте бот' WHERE status='sending'")
        db.conn.commit()
        self.token=os.getenv('MONITOR_BOT_TOKEN','')
        self.recipients=[s.strip() for s in os.getenv('MONITOR_NOTIFY_CHATS','').split(',') if s.strip()]
        self.lock=asyncio.Lock()

    def rules(self, kind='end_users'):
        key='monitor_triggers_realtors' if category(kind)=='realtors' else 'monitor_triggers'
        return json.loads(self.db.get(key)),json.loads(self.db.get('monitor_stops'))

    def compound_rules(self,kind):
        return [dict(r) for r in self.db.conn.execute('SELECT * FROM monitor_compounds WHERE category=? ORDER BY id',(category(kind),))]

    def match_rules(self,text,kind):
        if kind=='realtors' and explicit_buyer_request(text):return ['Явный запрос покупателя']
        triggers,stops=self.rules(kind)
        if matches(text,stops,[]):return []
        found=matches(text,triggers,[])
        for rule in self.compound_rules(kind):
            groups=json.loads(rule['groups_json'])
            if all(matches(text,alternatives,[]) for alternatives in groups):found.append(rule['name'])
        return found

    def notification_matches(self,text,kind):
        if kind=='realtors' and explicit_buyer_request(text):return ['Явный запрос покупателя']
        if kind=='realtors' and classify(text)!='buyer_request':return []
        triggers,stops=self.rules(kind)
        if matches(text,stops,[]):return []
        paused={(r['kind'],r['rule_key']) for r in self.db.conn.execute('SELECT kind,rule_key FROM monitor_notify_pauses WHERE category=?',(kind,))}
        result=matches(text,[t for t in triggers if ('word',t) not in paused],[])
        for r in self.compound_rules(kind):
            if ('compound',str(r['id'])) not in paused and all(matches(text,g,[]) for g in json.loads(r['groups_json'])):result.append(r['name'])
        return result

    async def notification_pause(self,request):
        data=await request.json();cat=category(data.get('category','end_users'));kind=data['kind'];paused=data['paused']
        if not isinstance(paused,bool) or kind not in ('word','compound'):raise ValueError()
        key=terms([data['key']])[0] if kind=='word' else str(int(data['key']))
        if kind=='word' and key not in self.rules(cat)[0]:raise web.HTTPNotFound()
        if kind=='compound' and not any(str(r['id'])==key for r in self.compound_rules(cat)):raise web.HTTPNotFound()
        if paused:self.db.conn.execute('INSERT OR IGNORE INTO monitor_notify_pauses VALUES (?,?,?)',(cat,kind,key))
        else:self.db.conn.execute('DELETE FROM monitor_notify_pauses WHERE category=? AND kind=? AND rule_key=?',(cat,kind,key))
        # Suppressed historic deliveries do not flood Telegram on resume.
        for row in self.db.conn.execute("SELECT DISTINCT h.* FROM monitor_hits h JOIN monitor_delivery d ON d.hit_id=h.id WHERE d.status='pending' AND h.category=?",(cat,)).fetchall():
            if not self.notification_matches(row['body'],cat):self.db.conn.execute("UPDATE monitor_delivery SET status='suppressed',error='Не подходит для Telegram: тип сообщения или настройки критерия' WHERE hit_id=? AND status='pending'",(row['id'],))
        self.db.conn.commit()
        return web.json_response({'ok':True})

    async def compound(self,request):
        data=await request.json();kind=category(data.get('category','end_users'))
        if data.get('action')=='remove':
            self.db.conn.execute('DELETE FROM monitor_compounds WHERE id=? AND category=?',(int(data['id']),kind))
        elif data.get('action')=='save':
            name=data.get('name','').strip();groups=data.get('groups')
            if not name or len(name)>100 or not isinstance(groups,list) or not 1<=len(groups)<=10:raise ValueError()
            if any(not isinstance(g,list) or not 1<=len(g)<=60 for g in groups):raise ValueError()
            groups=[terms(g) for g in groups]
            if data.get('id'):
                row=self.db.conn.execute('UPDATE monitor_compounds SET name=?,groups_json=? WHERE id=? AND category=?',(name,json.dumps(groups,ensure_ascii=False),int(data['id']),kind))
                if not row.rowcount:raise web.HTTPNotFound()
            else:
                if self.db.conn.execute('SELECT COUNT(*) FROM monitor_compounds WHERE category=?',(kind,)).fetchone()[0]>=100:raise ValueError()
                self.db.conn.execute('INSERT INTO monitor_compounds(category,name,groups_json) VALUES (?,?,?)',(kind,name,json.dumps(groups,ensure_ascii=False)))
        else:raise ValueError()
        self.db.conn.commit()
        return web.json_response({'ok':True})

    def blocked(self,key,handle):
        keys=[key or '', '@'+(handle or '').lower()]
        return self.db.conn.execute('SELECT 1 FROM monitor_blocks WHERE key IN (?,?)',keys).fetchone() is not None

    def record(self,chat,message):
        if getattr(message,'service',None) or getattr(message,'outgoing',False): return
        text=message.text or message.caption or ''
        if not text or not message.date: return
        date=message.date
        stamp=int(date.replace(tzinfo=dt.timezone.utc).timestamp() if date.tzinfo is None else date.timestamp())
        if stamp<chat['added_at']: return
        user=getattr(message,'from_user',None)
        sender=getattr(message,'sender_chat',None)
        if user:
            if getattr(user,'is_bot',False): return
            key='user:'+str(user.id)
            name=' '.join(x for x in [user.first_name,getattr(user,'last_name',None)] if x) or str(user.id)
            handle=username(user.username)
            author_url='https://t.me/'+handle if handle else 'tg://user?id='+str(user.id)
        elif sender:
            key='chat:'+str(sender.id)
            name=sender.title or 'Анонимный автор'
            handle=username(sender.username)
            author_url=chat_link(sender.id,handle)
        else:
            key='';name='Автор скрыт';handle=None;author_url=''
        if self.blocked(key,handle): return
        kind=category(dict(chat).get('category','end_users'))
        found=self.match_rules(text,kind)
        if not found:return
        url=chat_link(chat['chat_id'],chat['username'])
        self.db.conn.execute('''INSERT OR IGNORE INTO monitor_hits
          (chat_id,message_id,author_key,author_name,username,chat_title,chat_url,author_url,message_url,message_date,body,terms,created_at,category)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
          (chat['chat_id'],message.id,key,name,handle,chat['title'],url,author_url,url+'/'+str(message.id) if url else '',stamp,text,', '.join(found),now(),kind))
        hit=self.db.conn.execute('SELECT id FROM monitor_hits WHERE chat_id=? AND message_id=?',(chat['chat_id'],message.id)).fetchone()
        if hit:dedupe_hit(self.db.conn,hit['id'])

    async def scan(self,chat):
        client=self.pool.clients.get(chat['account_id'])
        if not client: raise RuntimeError('ACCOUNT_OFFLINE')
        batch=[m async for m in client.get_chat_history(chat['chat_id'],limit=100,offset_id=chat['scan_offset'])]
        top=max([chat['scan_top'],chat['cursor']]+[m.id for m in batch])
        finished=len(batch)<100
        for m in batch:
            if m.id<=chat['cursor']:
                finished=True;break
            if m.date:
                d=m.date if m.date.tzinfo else m.date.replace(tzinfo=dt.timezone.utc)
                if int(d.timestamp())<chat['added_at']:
                    finished=True;break
            self.record(chat,m)
        # Hits and pagination checkpoint are committed together. Full batches continue
        # backwards until the previous cursor, never dropping busy-chat messages.
        interval=int(self.db.get('monitor_interval'))*60
        self.db.conn.execute('''UPDATE monitor_chats SET cursor=?,scan_offset=?,scan_top=?,
            last_check=?,next_check=?,error='' WHERE chat_id=?''',
            (top if finished else chat['cursor'],0 if finished else batch[-1].id,
             0 if finished else top,now(),now()+(interval if finished else 15),chat['chat_id']))
        self.db.conn.commit()
        return len(batch)

    async def deliver(self):
        if not self.token or not self.recipients:return
        # Queue pending matches when a bot is configured, including ones collected earlier.
        for recipient in self.recipients:
            self.db.conn.execute('INSERT OR IGNORE INTO monitor_delivery(hit_id,recipient) SELECT id,? FROM monitor_hits WHERE duplicate_of IS NULL',(recipient,))
        self.db.conn.commit()
        rows=self.db.conn.execute("SELECT d.*,h.* FROM monitor_delivery d JOIN monitor_hits h ON h.id=d.hit_id WHERE h.duplicate_of IS NULL AND d.status='pending' AND d.next_at<=? ORDER BY h.id LIMIT 10",(now(),)).fetchall()
        async with ClientSession(timeout=ClientTimeout(total=20)) as session:
            for row in rows:
                if row['recipient'] not in self.recipients:continue
                if not self.notification_matches(row['body'],row['category']):
                    self.db.conn.execute("UPDATE monitor_delivery SET status='suppressed',error='Не подходит для Telegram: тип сообщения или настройки критерия' WHERE hit_id=? AND recipient=?",(row['hit_id'],row['recipient']))
                    self.db.conn.commit();continue
                if self.blocked(row['author_key'],row['username']):
                    self.db.conn.execute("UPDATE monitor_delivery SET status='suppressed' WHERE hit_id=? AND recipient=?",(row['hit_id'],row['recipient']))
                    self.db.conn.commit();continue
                self.db.conn.execute("UPDATE monitor_delivery SET status='sending' WHERE hit_id=? AND recipient=?",(row['hit_id'],row['recipient']))
                self.db.conn.commit()
                status,error,next_at='uncertain','Нет подтверждения Telegram; проверьте бот',0
                try:
                    async with session.post('https://api.telegram.org/bot'+self.token+'/sendMessage',json={
                        'chat_id':row['recipient'],'text':notification(row),'parse_mode':'HTML','disable_web_page_preview':True}) as response:
                        data=await response.json()
                    if data.get('ok'):status,error='sent',''
                    elif data.get('error_code')==429:
                        status,error,next_at='pending','Ожидание Telegram',now()+max(1,int(data.get('parameters',{}).get('retry_after',60)))
                    else:status,error='failed','Bot API: '+str(data.get('error_code','unknown'))
                except Exception: pass # Never log URLs containing the bot token.
                self.db.conn.execute('UPDATE monitor_delivery SET status=?,error=?,next_at=? WHERE hit_id=? AND recipient=?',(status,error,next_at,row['hit_id'],row['recipient']))
                self.db.conn.commit()
                if status=='pending':break
                await asyncio.sleep(.15)

    async def run(self):
        while True:
            try:
                if self.db.get('monitor_enabled')=='1':
                    async with self.lock:
                        chats=self.db.conn.execute('SELECT * FROM monitor_chats WHERE enabled=1 AND next_check<=? ORDER BY next_check LIMIT 10',(now(),)).fetchall()
                        deferred=set()
                        for chat in chats:
                            if chat['account_id'] in deferred:continue
                            try:
                                await asyncio.wait_for(self.scan(chat),timeout=90)
                            except FloodWait as exc:
                                self.db.conn.rollback()
                                wait=max(1,int(exc.value))
                                self.db.conn.execute('UPDATE monitor_chats SET next_check=?,error=? WHERE account_id=?',(now()+wait,'Telegram: ожидание '+str(wait)+' секунд',chat['account_id']))
                                self.db.conn.commit();deferred.add(chat['account_id'])
                            except Exception as exc:
                                self.db.conn.rollback()
                                self.db.conn.execute('UPDATE monitor_chats SET next_check=?,error=? WHERE chat_id=?',(now()+600,'Проверка не выполнена: '+type(exc).__name__,chat['chat_id']))
                                self.db.conn.commit()
                            await asyncio.sleep(1)
                    await self.deliver()
            except asyncio.CancelledError:raise
            except Exception:log.error('Monitor cycle failed (details withheld)')
            await asyncio.sleep(15)

    async def state(self,request):
        hits=[]
        for row in self.db.conn.execute('SELECT * FROM monitor_hits WHERE duplicate_of IS NULL ORDER BY id DESC LIMIT 200'):
            hit=dict(row)
            hit['delivery']=[dict(r) for r in self.db.conn.execute('SELECT status,error FROM monitor_delivery WHERE hit_id=?',(row['id'],))]
            hits.append(hit)
        return web.json_response({'enabled':self.db.get('monitor_enabled')=='1','interval':int(self.db.get('monitor_interval')),
           'notification_pauses':[dict(r) for r in self.db.conn.execute('SELECT * FROM monitor_notify_pauses')],'compounds':{k:[{'id':r['id'],'name':r['name'],'groups':json.loads(r['groups_json'])} for r in self.compound_rules(k)] for k in CATEGORIES},'triggers_by_category':{k:self.rules(k)[0] for k in CATEGORIES},'triggers':self.rules()[0],'stops':self.rules()[1], 'bot_ready':bool(self.token and self.recipients),
           'chats':[dict(r) for r in self.db.conn.execute('SELECT * FROM monitor_chats ORDER BY title')],
           'blocks':[dict(r) for r in self.db.conn.execute('SELECT * FROM monitor_blocks ORDER BY label')], 'hits':hits})

    async def settings(self,request):
        data=await request.json()
        interval=int(data['interval']);enabled=data['enabled']
        if not 1<=interval<=1440 or not isinstance(enabled,bool):raise ValueError()
        async with self.lock:
            self.db.set('monitor_interval',interval)
            self.db.set('monitor_enabled',int(enabled))
            # Preserve Telegram backoff; only reschedule successful regular scans.
            self.db.conn.execute("UPDATE monitor_chats SET next_check=COALESCE(last_check,0)+? WHERE error='' AND scan_offset=0",(interval*60,))
            self.db.conn.commit()
        return web.json_response({'ok':True})

    async def save_rules(self,request):
        data=await request.json();triggers=terms(data['triggers']);stops=terms(data['stops'])
        kind=category(data.get('category','end_users'))
        self.db.set('monitor_triggers_realtors' if kind=='realtors' else 'monitor_triggers',json.dumps(triggers,ensure_ascii=False))
        self.db.set('monitor_stops',json.dumps(stops,ensure_ascii=False))
        return web.json_response({'ok':True})

    async def block(self,request):
        data=await request.json();key=str(data['key']).strip().lower()
        if not re.fullmatch(r'(user:\d+|chat:-?\d+|@[a-z0-9_]{1,64})',key):raise ValueError()
        if data.get('remove'):
            self.db.conn.execute('DELETE FROM monitor_blocks WHERE key=?',(key,))
        else:
            label=str(data.get('label') or key)[:200]
            self.db.conn.execute('INSERT OR REPLACE INTO monitor_blocks VALUES (?,?)',(key,label))
        self.db.conn.commit()
        return web.json_response({'ok':True})

    async def discover(self,request):
        aid=int(request.query['account_id']);client=self.pool.clients.get(aid)
        if not client:return web.json_response({'error':'Аккаунт не подключён к веб-приложению.'},status=409)
        result=[]
        try:
            async with self.lock:
                async with asyncio.timeout(60):
                    async for d in client.get_dialogs(limit=1000):
                        c=d.chat
                        if str(c.type).lower().split('.')[-1] in ('group','supergroup'):
                            result.append({'id':c.id,'title':c.title,'username':c.username})
        except Exception:return web.json_response({'error':'Не удалось загрузить чаты. Повторите позже.'},status=502)
        return web.json_response({'chats':result,'note':'До 1000 последних диалогов; остальные можно добавить по ID или @username.'})

    async def chat(self,request):
        data=await request.json()
        async with self.lock:
            if data.get('action')=='category':
                kind=category(data.get('category'))
                result=self.db.conn.execute('UPDATE monitor_chats SET category=? WHERE chat_id=?',(kind,int(data['chat_id'])))
                if not result.rowcount:raise web.HTTPNotFound()
                self.db.conn.commit()
                return web.json_response({'ok':True})
            kind=category(data.get('category','end_users'))
            if data.get('action') in ('toggle','remove'):
                cid=int(data['chat_id'])
                if data['action']=='remove':self.db.conn.execute('DELETE FROM monitor_chats WHERE chat_id=?',(cid,))
                else:self.db.conn.execute('UPDATE monitor_chats SET enabled=1-enabled WHERE chat_id=?',(cid,))
                self.db.conn.commit()
                return web.json_response({'ok':True})
            aid=int(data['account_id']);client=self.pool.clients.get(aid)
            if not client:return web.json_response({'error':'Сначала подключите аккаунт в разделе «Аккаунты».'},status=409)
            target=str(data['target']).strip()
            target=re.sub(r'^https?://t\.me/','',target).rstrip('/')
            if re.fullmatch(r'-\d+',target):target=int(target)
            elif re.fullmatch(r'@?[A-Za-z0-9_]{1,64}',target):target=target.lstrip('@')
            else:return web.json_response({'error':'Укажите ID группы, @username или публичную ссылку. Для приватной группы выберите её из списка.'},status=400)
            try:
                async with asyncio.timeout(45):
                    c=await client.get_chat(target)
                    if str(c.type).lower().split('.')[-1] not in ('group','supergroup'):raise ValueError()
                    member=await client.get_chat_member(c.id,'me')
                    if str(member.status).lower().split('.')[-1] not in ('owner','administrator','member','restricted'):raise ValueError()
                    if getattr(member,'is_member',True) is False:raise ValueError()
                    latest=[m.id async for m in client.get_chat_history(c.id,limit=1)]
            except Exception:return web.json_response({'error':'Не удалось подтвердить доступ к группе. Аккаунт должен уже состоять в ней.'},status=400)
            self.db.conn.execute('''INSERT OR IGNORE INTO monitor_chats(chat_id,account_id,title,username,added_at,cursor,category) VALUES (?,?,?,?,?,?,?)''',(c.id,aid,c.title or str(c.id),c.username,now(),max(latest,default=0),kind))
            self.db.conn.commit()
        return web.json_response({'ok':True})

    async def preview(self,request):
        data=await request.json();text=data.get('text','')
        if not isinstance(text,str) or len(text)>10000:raise ValueError()
        return web.json_response({'matches':self.match_rules(text,category(data.get('category','end_users')))})


def install(app,db,pool):
    from .monitor_workflow import RadarMonitor
    monitor=RadarMonitor(db,pool)
    for path,method,handler in [('notification-pause','post',monitor.notification_pause),('compound','post',monitor.compound),('state','get',monitor.state),('settings','post',monitor.settings),('rules','post',monitor.save_rules),('blocks','post',monitor.block),('discover','get',monitor.discover),('chats','post',monitor.chat),('preview','post',monitor.preview),('word','post',monitor.word),('hit','post',monitor.hit),('retention','post',monitor.retention),('run','post',monitor.request_run)]:
        getattr(app.router,'add_'+method)('/outreach/api/monitor/'+path,handler)
    async def start(app):app['monitor_task']=asyncio.create_task(monitor.run())
    async def stop(app):
        task=app.get('monitor_task')
        if task:
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass
    app.on_startup.append(start)
    # on_shutdown occurs before the existing cleanup closes the shared database.
    app.on_shutdown.append(stop)
    return monitor
