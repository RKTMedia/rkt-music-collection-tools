"""Append recovery plan without discarding existing jobs, links or captures."""
import csv
from pathlib import Path
from finder import norm
ROOT=Path(__file__).parent

def apply(db,root=ROOT):
    p=root/'recovery_tracks.csv'; q=root/'recovery_queries.csv'
    db.execute('''CREATE TABLE IF NOT EXISTS recovery_scope(track_id TEXT PRIMARY KEY REFERENCES tracks(id),scope TEXT NOT NULL,reason TEXT,target_artist TEXT,target_track TEXT,target_album TEXT)''')
    if not p.exists() and not q.exists(): return
    if not p.exists() or not q.exists(): raise ValueError('Recovery requires both CSV files')
    with p.open(encoding='utf-8-sig',newline='') as f: scopes=list(csv.DictReader(f,delimiter=';'))
    with q.open(encoding='utf-8-sig',newline='') as f: queries=list(csv.DictReader(f,delimiter=';'))
    ids={r['id']:r['position'] for r in db.execute('SELECT id,position FROM tracks')}
    if any(r['track_id'] not in ids for r in scopes+queries):raise ValueError('Recovery plan does not match local track IDs. Use original v0.5.0 database.')
    modes={r['track_id']:r['scope'] for r in scopes}
    if len(modes)!=len(scopes) or any(m not in ('search','skip','original_soundtrack') for m in modes.values()):raise ValueError('Invalid recovery scope')
    with db:
        for r in scopes:
            db.execute('INSERT OR REPLACE INTO recovery_scope VALUES (?,?,?,?,?,?)',(r['track_id'],r['scope'],r['scope_reason'],r['target_artist'],r['target_track'],r['target_album']))
        for r in queries:
            tid=r['track_id']; text=r['query'].strip(); key=norm(text)
            if not text or modes.get(tid) not in ('search','original_soundtrack'):raise ValueError('Invalid recovery query')
            db.execute('INSERT OR IGNORE INTO review_jobs(qkey,query,priority,position) VALUES (?,?,?,?)',(key,text,8,ids[tid]))
            jid=db.execute('SELECT jid FROM review_jobs WHERE qkey=?',(key,)).fetchone()[0]
            db.execute('INSERT OR IGNORE INTO review_links VALUES (?,?,?)',(tid,jid,'recovery:'+r['kind']))
        db.execute('INSERT OR REPLACE INTO review_meta VALUES (?,?)',('recovery_plan','2026-12-14-r1'))
