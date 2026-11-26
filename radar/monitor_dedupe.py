"""Durable author/text deduplication; originals remain recoverable in the database."""
import hashlib
import unicodedata
WINDOW=7*86400

def fingerprint(text):
    text=unicodedata.normalize('NFKC',text or '').casefold().replace('ё','е')
    for char in ('\u200b','\ufeff','\u2060'):text=text.replace(char,'')
    return hashlib.sha256(' '.join(text.split()).encode()).hexdigest()

def assign(conn,hit_id):
    row=conn.execute('SELECT * FROM monitor_hits WHERE id=?',(hit_id,)).fetchone()
    if not row or row['text_fingerprint'] is not None:return
    key=row['author_key'] or 'unknown-chat:'+str(row['chat_id'])
    digest=fingerprint(row['body']);stamp=row['message_date'] or row['created_at']
    match=conn.execute('''SELECT * FROM monitor_hits WHERE dedupe_author=? AND text_fingerprint=?
        AND duplicate_of IS NULL AND message_date BETWEEN ? AND ? AND id!=? ORDER BY id LIMIT 1''',
        (key,digest,stamp-WINDOW,stamp+WINDOW,hit_id)).fetchone()
    parent=match['id'] if match else None
    conn.execute('UPDATE monitor_hits SET dedupe_author=?,text_fingerprint=?,duplicate_of=? WHERE id=?',(key,digest,parent,hit_id))
    if parent and 'note' in row.keys() and row['note'] and row['note']!=match['note']:
        conn.execute('UPDATE monitor_hits SET note=? WHERE id=?',((match['note'] or '')+'\n\nИз повторной карточки '+str(hit_id)+':\n'+row['note'],parent))
    return parent

def setup(conn):
    columns={r[1] for r in conn.execute('PRAGMA table_info(monitor_hits)')}
    for name,kind in [('dedupe_author','TEXT'),('text_fingerprint','TEXT'),('duplicate_of','INTEGER')]:
        if name not in columns:conn.execute('ALTER TABLE monitor_hits ADD COLUMN '+name+' '+kind)
    conn.execute('CREATE INDEX IF NOT EXISTS monitor_dedupe_lookup ON monitor_hits(dedupe_author,text_fingerprint,message_date)')
    pending=[dict(r) for r in conn.execute('SELECT * FROM monitor_hits WHERE text_fingerprint IS NULL')]
    # Keep the most useful existing card (confirmed/manual response, then active).
    pending.sort(key=lambda r:(not bool(r.get('written_at')),not bool(r.get('manual_written_at')),bool(r.get('archived_at')),r.get('status')!='planned',r['id']))
    for row in pending:assign(conn,row['id'])
    # If any copy already reached this recipient, do not send the retained card again.
    for d in conn.execute("SELECT h.duplicate_of parent,d.recipient,d.status,d.error FROM monitor_delivery d JOIN monitor_hits h ON h.id=d.hit_id WHERE h.duplicate_of IS NOT NULL AND d.status IN ('sent','uncertain','sending')").fetchall():
        status='sent' if d['status']=='sent' else 'uncertain'
        conn.execute('INSERT OR IGNORE INTO monitor_delivery(hit_id,recipient,status,error) VALUES (?,?,?,?)',(d['parent'],d['recipient'],status,d['error']))
        conn.execute("UPDATE monitor_delivery SET status=?,error=? WHERE hit_id=? AND recipient=? AND status IN ('pending','failed')",(status,d['error'],d['parent'],d['recipient']))
    conn.execute("UPDATE monitor_delivery SET status='suppressed',error='Повтор сообщения' WHERE hit_id IN (SELECT id FROM monitor_hits WHERE duplicate_of IS NOT NULL) AND status IN ('pending','failed')")
