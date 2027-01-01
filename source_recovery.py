"""Local source repair: validate source identity and retain independent progress."""
import base64, binascii, re, os, tempfile
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import stage3
from common import now

MAX_BYTES = 16*1024*1024

def init(db):
    db.execute('''CREATE TABLE IF NOT EXISTS source_recovery(
        topic_id TEXT PRIMARY KEY REFERENCES jobs(topic_id),
        state TEXT NOT NULL DEFAULT 'pending', detail TEXT, checked_at TEXT)''')
    # Never create new approvals. Only repair existing approved selections.
    db.execute('''INSERT OR IGNORE INTO source_recovery(topic_id)
        SELECT q.topic_id FROM final_stage3_jobs q JOIN stage3_approval a USING(topic_id)
        LEFT JOIN download_jobs j USING(topic_id)
        WHERE a.decision='approve' AND coalesce(j.state,'') <> 'complete' ''')

def stats(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_recovery'").fetchone():return {}
    return dict(db.execute('SELECT state,count(*) FROM source_recovery GROUP BY state'))

def next_job(db):
    row=db.execute('''SELECT r.topic_id,q.title,d.topic_url,d.download_url,d.info_hash FROM source_recovery r
      JOIN final_stage3_jobs q USING(topic_id) JOIN stage3_approval a USING(topic_id)
      LEFT JOIN delivery d USING(topic_id)
      WHERE r.state='pending' AND a.decision='approve' ORDER BY q.priority,r.topic_id LIMIT 1''').fetchone()
    return dict(topic_id=row['topic_id'],title=row['title'],url=row['topic_url'],download_url=row['download_url'],stats=stats(db)) if row else dict(url=None,stats=stats(db))

def next_download(db):
    row=db.execute('''SELECT j.topic_id,j.title FROM download_jobs j
      JOIN source_recovery r USING(topic_id) JOIN stage3_approval a USING(topic_id)
      JOIN final_stage3_jobs q USING(topic_id)
      WHERE r.state='restored' AND j.state='pending' AND a.decision='approve'
      ORDER BY q.priority,j.topic_id LIMIT 1''').fetchone()
    if row:return dict(topic_id=row['topic_id'],title=row['title'],ready=True,stats=stats(db))
    return next_job(db)

def fail(db,o):
    with db:
        db.execute("UPDATE source_recovery SET state='error',detail=?,checked_at=? WHERE topic_id=? AND state='pending'",(str(o.get('reason','No source'))[:500],now(),o['topic_id']))
    return {'ok':True}

def retry(db):
    with db:db.execute("UPDATE source_recovery SET state='pending',detail=NULL WHERE state='error'")

def capture(db,o,data_dir):
    tid=str(o['topic_id'])
    row=db.execute('''SELECT r.state,a.decision,a.rights_basis,d.info_hash,d.topic_url,j.info_hash AS job_hash,j.state AS job_state
      FROM source_recovery r JOIN stage3_approval a USING(topic_id) LEFT JOIN delivery d USING(topic_id)
      LEFT JOIN download_jobs j USING(topic_id) WHERE r.topic_id=?''',(tid,)).fetchone()
    if not row or row['decision']!='approve' or not row['rights_basis'].strip():raise ValueError('Source is not approved')
    if row['state']!='pending':return {'duplicate':True}
    if o.get('schema')!=2 or o.get('url')!=row['topic_url']:raise ValueError('Unexpected source page')
    expected=(row['job_hash'] or row['info_hash'] or '').lower()
    if not re.fullmatch('[a-f0-9]{40}',expected):raise ValueError('Missing expected BTIH')
    kind=o.get('kind'); source='';mag=''
    if kind=='torrent':
        try:raw=base64.b64decode(o['data'],validate=True)
        except (ValueError,binascii.Error):raise ValueError('Invalid torrent encoding') from None
        if len(raw)>MAX_BYTES:raise ValueError('Torrent file too large')
        try:h=stage3.torrent_hash(raw)
        except (ValueError,IndexError,RecursionError,OverflowError):raise ValueError('Invalid torrent file') from None
        if h!=expected:raise ValueError('Torrent info hash changed; source not replaced')
        target=Path(data_dir).resolve()/'source_files'/f'{expected}.torrent';target.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=target.parent)
        try:
            with os.fdopen(fd,'wb') as f:f.write(raw)
            os.replace(tmp,target)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        source=str(target)
    elif kind=='magnet':
        mag=o.get('magnet','')
        if not isinstance(mag,str) or len(mag)>32768 or stage3.source_hash(mag)!=expected:raise ValueError('Magnet info hash changed')
        if not parse_qs(urlsplit(mag).query).get('tr'):raise ValueError('Magnet has no tracker parameters')
        source=mag
    else:raise ValueError('No verified source')
    with db:
        db.execute('UPDATE stage3_approval SET authorized_source=? WHERE topic_id=?',(source,tid))
        # Do not reset complete downloads. Existing client entries are reconciled on launch.
        db.execute("UPDATE download_jobs SET source=?,state=CASE WHEN state='complete' THEN state ELSE 'pending' END,error=NULL,updated_at=? WHERE topic_id=?",(source,now(),tid))
        if mag:db.execute('UPDATE delivery SET magnet_uri=? WHERE topic_id=?',(mag,tid))
        db.execute("UPDATE source_recovery SET state='restored',detail=?,checked_at=? WHERE topic_id=?",(kind,now(),tid))
    return {'state':'restored','kind':kind}
