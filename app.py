"""RKT unified workflow. All mutable stages share one SQLite database."""
import argparse, json, os, re, sqlite3, threading, time, tempfile, shutil, webbrowser, zipfile
from pathlib import Path
from contextlib import closing
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
import finder,review,stage2,stage3,research_queue,source_recovery
VERSION='0.10.5'; ROOT=Path(__file__).resolve().parent; DATA=ROOT/'data'; DB=DATA/'rkt.sqlite3'
LOCK=threading.RLock(); TASK={'running':False,'mode':'','message':''}; STOP=threading.Event()
MODES={'search','details','sources','download','audit'}

def init(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS stage2_approval(track_id TEXT REFERENCES tracks(id),topic_id TEXT,decision TEXT NOT NULL CHECK(decision IN ('candidate','investigate','alternative','exclude','hold')),reason TEXT,priority INTEGER DEFAULT 100,PRIMARY KEY(track_id,topic_id));
    CREATE TABLE IF NOT EXISTS stage3_approval(topic_id TEXT PRIMARY KEY REFERENCES jobs(topic_id),decision TEXT NOT NULL DEFAULT 'hold' CHECK(decision IN ('approve','hold','reject')),reason TEXT,rights_basis TEXT DEFAULT '',authorized_source TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS card_evidence(topic_id TEXT PRIMARY KEY REFERENCES jobs(topic_id),post_text TEXT NOT NULL,spoiler_text_json TEXT NOT NULL,checked_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS final_choices(track_id TEXT REFERENCES tracks(id),topic_id TEXT REFERENCES jobs(topic_id),decision TEXT NOT NULL CHECK(decision IN ('select','reserve','reject','hold')),reason TEXT,verified_dr REAL,evidence_ref TEXT,confidence TEXT,PRIMARY KEY(track_id,topic_id));
    CREATE TABLE IF NOT EXISTS research_notes(name TEXT PRIMARY KEY,content_json TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS research_snapshots(name TEXT PRIMARY KEY,content_csv TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS workflow_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS workflow_events(id INTEGER PRIMARY KEY,stamp TEXT,mode TEXT,action TEXT,detail TEXT);
    CREATE INDEX IF NOT EXISTS idx_review_hits_topic ON review_hits(topic_id);
    CREATE INDEX IF NOT EXISTS idx_approval_topic ON stage2_approval(topic_id);
    ''')
    with db:
        # Seed existing moderated links once; do not override subsequent moderation.
        if not db.execute("SELECT 1 FROM workflow_meta WHERE key='seeded'").fetchone():
            db.execute('INSERT INTO stage2_approval(track_id,topic_id,decision,reason) SELECT track_id,topic_id,decision,reason FROM links')
            db.execute("INSERT INTO workflow_meta VALUES('seeded','1')")
        db.execute("INSERT OR REPLACE INTO workflow_meta VALUES('version',?)",(VERSION,))
        db.execute("INSERT OR IGNORE INTO workflow_meta VALUES('mode','download')")

    if research_queue.enabled(db):
        with db:source_recovery.init(db)

def verify(db):
    check=db.execute('pragma integrity_check').fetchone()[0]; fk=db.execute('pragma foreign_key_check').fetchall()
    if check!='ok' or fk:raise ValueError(f'Integrity: {check}; foreign keys: {len(fk)}')
    return {'integrity':check,'fk_errors':len(fk)}

def event(db,mode,action,detail=''):
    db.execute('INSERT INTO workflow_events(stamp,mode,action,detail) VALUES(?,?,?,?)',(finder.now(),mode,action,str(detail)[:1500]))

def sync_approvals(db):
    """Materialize approved moderation rows, preserve captures and historical links."""
    with db:
        for r in db.execute("SELECT * FROM stage2_approval WHERE decision IN ('candidate','investigate','alternative')").fetchall():
            t=db.execute('SELECT * FROM tracks WHERE id=?',(r['track_id'],)).fetchone()
            scope=db.execute("SELECT * FROM recovery_scope WHERE track_id=? AND scope='original_soundtrack'",(r['track_id'],)).fetchone()
            h=db.execute('SELECT * FROM review_hits WHERE topic_id=? ORDER BY checked_at DESC LIMIT 1',(r['topic_id'],)).fetchone()
            if not h or not t:raise ValueError('Unknown approval: '+str((r['track_id'],r['topic_id'])))
            db.execute('INSERT OR IGNORE INTO jobs(topic_id,title,category,author,size) VALUES(?,?,?,?,?)',(h['topic_id'],h['title'],h['category'],h['author'],h['size']))
            db.execute('INSERT INTO links VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(track_id,topic_id) DO UPDATE SET decision=excluded.decision,reason=excluded.reason',(t['id'],h['topic_id'],r['decision'],r['reason'],scope['target_artist'] if scope else t['artist'],scope['target_track'] if scope else t['track'],scope['target_album'] if scope else t['album'],t['catalog'],t['dr_track']))
        db.execute("INSERT OR IGNORE INTO stage3_approval(topic_id) SELECT topic_id FROM jobs WHERE state IN ('collected','partial')")

ACTIVE2="EXISTS(SELECT 1 FROM stage2_approval a WHERE a.topic_id=jobs.topic_id AND a.decision IN ('candidate','investigate','alternative'))"
def stats2(db):
    if research_queue.enabled(db):return research_queue.stats(db)
    return dict(db.execute(f'SELECT state,count(*) FROM jobs WHERE {ACTIVE2} GROUP BY state'))
def next2(db):
    if research_queue.enabled(db):return research_queue.next_job(db)
    r=db.execute(f"SELECT topic_id,title FROM jobs WHERE state='pending' AND {ACTIVE2} ORDER BY (SELECT min(priority) FROM stage2_approval a WHERE a.topic_id=jobs.topic_id AND a.decision IN ('candidate','investigate','alternative')),rowid LIMIT 1").fetchone()
    return dict(topic_id=r['topic_id'],title=r['title'],url=stage2.url(r['topic_id']),stats=stats2(db)) if r else dict(url=None,stats=stats2(db))
def download_stats(db):
    if not research_queue.enabled(db):
        return dict(db.execute('SELECT state,count(*) FROM download_jobs GROUP BY state'))
    result=dict(db.execute("""SELECT CASE WHEN j.state IS NOT NULL THEN j.state
        WHEN a.decision='reject' THEN 'rejected'
        WHEN a.decision='approve' AND trim(a.authorized_source)<>'' AND trim(a.rights_basis)<>'' THEN 'ready'
        ELSE 'awaiting_source' END AS status,count(*)
        FROM final_stage3_jobs q LEFT JOIN stage3_approval a USING(topic_id)
        LEFT JOIN download_jobs j USING(topic_id) GROUP BY status"""))
    return result

def download_scope(db):
    if not research_queue.enabled(db):return {'tracks':0,'editions':0,'links':0}
    return dict(db.execute('SELECT count(DISTINCT track_id) AS tracks,count(DISTINCT topic_id) AS editions,count(*) AS links FROM final_stage3_cards').fetchone())

def stats(db):
    return dict(version=VERSION,mode=db.execute("SELECT value FROM workflow_meta WHERE key='mode'").fetchone()[0],search=review.stats(db),details=stats2(db),sources=source_recovery.stats(db) if research_queue.enabled(db) else {},download=download_stats(db),download_scope=download_scope(db),audit=dict(db.execute('SELECT state,count(*) FROM files GROUP BY state')),tracks=db.execute('SELECT count(*) FROM tracks').fetchone()[0],approved=db.execute("SELECT count(*) FROM stage3_approval WHERE decision='approve'").fetchone()[0],selected_tracks=db.execute("SELECT count(DISTINCT track_id) FROM final_choices WHERE decision='select'").fetchone()[0],selected_editions=db.execute("SELECT count(DISTINCT topic_id) FROM final_choices WHERE decision='select'").fetchone()[0],task=dict(TASK))

def import_excel(db,path):
    rows=finder.read_queue(path)
    with db:
        for pos,r in enumerate(rows):
            old=db.execute('SELECT * FROM tracks WHERE id=?',(r['id'],)).fetchone()
            if old and any(finder.norm(old[k])!=finder.norm(r[k]) for k in ('artist','track')):raise ValueError('ID reused for different track: '+r['id'])
            qid=None
            if r['query']:
                db.execute('INSERT OR IGNORE INTO queries(qkey,query) VALUES(?,?)',(finder.norm(r['query']),r['query']));qid=db.execute('SELECT qid FROM queries WHERE qkey=?',(finder.norm(r['query']),)).fetchone()[0]
            fields=list(finder.TRACK_FIELDS)+['qid','position'];values=[r[k] for k in finder.TRACK_FIELDS]+[qid,pos]
            db.execute(f'INSERT INTO tracks({",".join(fields)}) VALUES({",".join("?" for _ in fields)}) ON CONFLICT(id) DO UPDATE SET '+','.join(k+'=excluded.'+k for k in fields if k!='id'),values)
        event(db,'search','import_excel',len(rows))
    review.setup(db)
    return len(rows)

def prepare_download(db):
    """Only explicitly authorized local files/magnets. No automatic tracker fetching."""
    with db:
        for r in db.execute("SELECT a.*,j.title,j.author,j.size,j.state,d.dr_album FROM stage3_approval a JOIN jobs j USING(topic_id) LEFT JOIN details d USING(topic_id) WHERE a.decision='approve'").fetchall():
            if r['state'] not in ('collected','partial'):raise ValueError('Card not collected: '+r['topic_id'])
            if not r['rights_basis'].strip() or not r['authorized_source'].strip():raise ValueError('Rights basis and authorized source required: '+r['topic_id'])
            src=r['authorized_source'].strip();h=stage3.source_hash(src)
            expected=db.execute('SELECT info_hash FROM delivery WHERE topic_id=?',(r['topic_id'],)).fetchone()
            if expected and expected[0] and expected[0].lower()!=h:raise ValueError('Authorized source hash differs from collected edition: '+r['topic_id'])
            if not src.startswith('magnet:'):src=str(Path(src).expanduser().resolve())
            existing=db.execute('SELECT info_hash FROM download_jobs WHERE topic_id=?',(r['topic_id'],)).fetchone()
            if existing and existing[0]!=h:raise ValueError('Source changed: '+r['topic_id'])
            db.execute('INSERT OR IGNORE INTO download_jobs(topic_id,title,author,size,expected_dr,rights_basis,source,info_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',(r['topic_id'],r['title'],r['author'],r['size'],str(r['dr_album'] or ''),r['rights_basis'],src,h,finder.now()))

def export_snapshot(db,data=DATA):
    # SQLite backup includes committed WAL data. Never copy a live main file alone.
    data.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=data) as tmp:
        p=Path(tmp)/'rkt.sqlite3'
        with closing(sqlite3.connect(p)) as dst:db.backup(dst);dst.execute('pragma journal_mode=delete');verify(dst)
        zp=Path(tmp)/'export.zip'
        with zipfile.ZipFile(zp,'w',zipfile.ZIP_DEFLATED) as z:
            z.write(p,'rkt.sqlite3');z.writestr('manifest.json',json.dumps(stats(db),ensure_ascii=False,indent=2))
        os.replace(zp,data/'RKT_EXPORT.zip')
    return {'ok':True,'file':'data/RKT_EXPORT.zip'}

def qbit_config():
    cfg=json.loads((ROOT/'local_config.json').read_text(encoding='utf-8-sig'))['qbit']
    pwd=os.environ.get('RKT_QBIT_PASSWORD') or cfg.get('password','')
    client=stage3.Qbit(cfg['url'],cfg.get('username','admin'),pwd)
    dest=Path(cfg['save_path']).expanduser().resolve();dest.mkdir(parents=True,exist_ok=True)
    return client,dest,cfg.get('category','RKT Music')

def task_run(mode,options,path):
    try:
        if mode=='download':
            with closing(finder.connect(path)) as db:
                prepare_download(db);client,dest,category=qbit_config()
                # Explicit start only. Revoked approvals cannot submit.
                if not STOP.is_set():stage3.submit(db,client,dest,category,stop=STOP)
                while not STOP.is_set() and db.execute("SELECT 1 FROM download_jobs WHERE state IN ('active','submitted') LIMIT 1").fetchone():
                    if STOP.wait(30):break
                    stage3.reconcile(db,client)
        elif mode=='audit':
            import stage4
            if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):raise ValueError('Install FFmpeg and ffprobe in PATH')
            with closing(finder.connect(path)) as db:
                roots=[Path(options['root'])] if options.get('root') else [Path(r[0]) for r in db.execute("SELECT DISTINCT content_path FROM download_jobs WHERE state='complete' AND content_path IS NOT NULL")]
                # Single file downloads: scan parent, compare by actual file path.
                if any(not r.exists() for r in roots):raise ValueError('Audit path missing; check local content path')
                roots=list(dict.fromkeys(r if r.is_dir() else r.parent for r in roots))
                if not roots:raise ValueError('No completed local files or audit root specified')
                for root in roots:
                    if STOP.is_set():break
                    stage4.scan(db,[root],'ffmpeg','ffprobe',shutil.which('fpcalc'),1800,stop=STOP)
                if not STOP.is_set():compare_local(db)
        if STOP.is_set():TASK['message']='Остановлено; прогресс сохранён'
        elif mode=='download':
            with closing(finder.connect(path)) as db:
                ds=download_stats(db);sr=source_recovery.stats(db)
            TASK['message']='Stage 3: '+(' | '.join(f'{k}: {v}' for k,v in ds.items()) or 'нет заданий')
            if sr.get('pending',0) or sr.get('error',0):TASK['message']+='; источники: '+ ' | '.join(f'{k}: {v}' for k,v in sr.items())
        else:TASK['message']='Выполнение завершено'
    except Exception as e:TASK['message']=str(e)
    finally:
        TASK['running']=False
        try:
            with LOCK,closing(finder.connect(path)) as db:export_snapshot(db,path.parent)
        except Exception as e:TASK['message']+='; экспорт: '+str(e)

def compare_local(db):
    from collections import defaultdict
    from common import norm
    dr=defaultdict(list)
    for r in db.execute('SELECT topic_id,dr_tracks_json FROM details'):
        for x in json.loads(r['dr_tracks_json']):dr[r['topic_id']].append(x)
    roots={r[0]:Path(r[1]).resolve() for r in db.execute("SELECT topic_id,content_path FROM download_jobs WHERE state='complete' AND content_path IS NOT NULL")}
    files=db.execute("SELECT * FROM files WHERE state='ok' AND EXISTS(SELECT 1 FROM scan_members m WHERE m.path=files.path)").fetchall()
    with db:
        db.execute('DELETE FROM comparisons');db.execute('DELETE FROM coverage')
        for r in db.execute('SELECT * FROM links').fetchall():
            root=roots.get(r['topic_id']);expected=norm(r['track'])
            if root is None:continue
            matches=[f for f in files if (Path(f['path'])==root or root in Path(f['path']).parents) and expected and norm(f['title'])==expected]
            vals={float(x['dr']) for x in dr[r['topic_id']] if norm(re.sub(r'^\s*\d+[\s.\-]+','',x['track']))==expected}
            ev=next(iter(vals)) if len(vals)==1 else None
            for f in matches:
                mv=f['dr_est'];delta=round(mv-ev,2) if ev is not None and mv is not None else None
                db.execute('INSERT INTO comparisons VALUES(?,?,?,?,?,?,?,?)',(r['topic_id'],r['track_id'],f['path'],r['track'],ev,mv,delta,'review_delta_proxy' if delta is not None and abs(delta)>2 else 'matched_title_only'))
            db.execute('INSERT INTO coverage VALUES(?,?,?,?,?,?)',(r['topic_id'],r['track_id'],r['artist'],r['track'],'matched_title_only' if len(matches)==1 else 'ambiguous' if matches else 'not_matched',len(matches)))

def make_server(path=DB,port=8765):
    origin=f'http://127.0.0.1:{port}'
    class Handler(BaseHTTPRequestHandler):
        def allowed(self):
            o=self.headers.get('Origin','');return o if o==origin or re.fullmatch(r'chrome-extension://[a-p]{32}',o) else None
        def send(self,obj,status=200,ctype='application/json; charset=utf-8'):
            b=obj if isinstance(obj,bytes) else json.dumps(obj,ensure_ascii=False).encode();self.send_response(status);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(b)));self.send_header('Cache-Control','no-store');self.send_header('Vary','Origin');self.send_header('X-Content-Type-Options','nosniff')
            if self.allowed():self.send_header('Access-Control-Allow-Origin',self.allowed())
            self.end_headers();self.wfile.write(b)
        def do_OPTIONS(self):
            if not self.allowed():return self.send({'error':'origin forbidden'},403)
            self.send_response(204);self.send_header('Access-Control-Allow-Origin',self.allowed());self.send_header('Access-Control-Allow-Methods','GET,POST,OPTIONS');self.send_header('Access-Control-Allow-Headers','Content-Type');
            if self.headers.get('Access-Control-Request-Private-Network')=='true':self.send_header('Access-Control-Allow-Private-Network','true')
            self.send_header('Content-Length','0');self.end_headers()
        def do_GET(self):
            if self.headers.get('Host')!=f'127.0.0.1:{port}' or (self.headers.get('Origin') and not self.allowed()):return self.send({'error':'forbidden'},403)
            try:
                if self.path=='/':return self.send((ROOT/'dashboard.html').read_bytes(),ctype='text/html; charset=utf-8')
                if self.path=='/health':return self.send({'ok':True,'version':VERSION})
                with LOCK,closing(finder.connect(path)) as db:
                    if self.path=='/status':return self.send(stats(db))
                    if self.path=='/search/next':return self.send(review.next_job(db))
                    if self.path=='/details/next':return self.send(next2(db))
                    if self.path=='/sources/next':return self.send(source_recovery.next_job(db))
                    if self.path=='/sources/next_download':return self.send(source_recovery.next_download(db))
                return self.send({'error':'not found'},404)
            except Exception as e:return self.send({'error':str(e)},500)
        def do_POST(self):
            if not self.allowed() or self.headers.get('Host')!=f'127.0.0.1:{port}' or self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.send({'error':'forbidden'},403)
            try:
                n=int(self.headers.get('Content-Length',0));
                if not 0<n<(24*1024*1024 if self.path=='/sources/capture' else 4000000):raise ValueError('Invalid request length')
                o=json.loads(self.rfile.read(n));action=self.path
                with LOCK,closing(finder.connect(path)) as db:
                    selected=db.execute("SELECT value FROM workflow_meta WHERE key='mode'").fetchone()[0]
                    if action.startswith(('/search/','/details/','/sources/')) and ((action.split('/')[1]!=selected and not (selected=='download' and action.startswith('/sources/'))) or TASK['running']):raise ValueError('Selected mode differs or local task is running')
                    if action=='/mode':
                        mode=o['mode'];
                        if mode not in MODES:raise ValueError('Unknown mode')
                        if TASK['running']:raise ValueError('Stop current local task first')
                        with db:db.execute("UPDATE workflow_meta SET value=? WHERE key='mode'",(mode,));event(db,mode,'select')
                        if mode=='details' and not research_queue.enabled(db):sync_approvals(db)
                        res={'ok':True}
                    elif action=='/search/capture':res=review.capture(db,o)
                    elif action=='/search/defer':res=review.record_failure(db,o)
                    elif action=='/search/retry':review.retry_errors(db);res={'ok':True}
                    elif action=='/sources/capture':res=source_recovery.capture(db,o,path.parent)
                    elif action=='/sources/defer':res=source_recovery.fail(db,o)
                    elif action=='/sources/retry':source_recovery.retry(db);res={'ok':True}
                    elif action=='/sources/check':
                        qbit_config();res={'ok':True}
                    elif action=='/sources/submit':
                        if selected!='download':raise ValueError('Select Stage 3 downloads')
                        client,dest,category=qbit_config();res=stage3.submit_verified(db,client,str(o['topic_id']),dest,category)
                    elif action=='/details/capture':
                        if research_queue.enabled(db):res=research_queue.capture(db,o)
                        else:
                            if not db.execute(f'SELECT 1 FROM jobs WHERE topic_id=? AND {ACTIVE2}',(o['topic_id'],)).fetchone():raise ValueError('Topic not approved')
                            res=stage2.capture(db,o)
                            with db:db.execute('INSERT OR IGNORE INTO stage3_approval(topic_id) VALUES(?)',(o['topic_id'],))
                    elif action=='/details/defer':res=research_queue.defer(db,o) if research_queue.enabled(db) else stage2.defer(db,o)
                    elif action=='/details/retry':
                        if research_queue.enabled(db):research_queue.retry(db)
                        else:
                            with db:db.execute(f"UPDATE jobs SET state='pending' WHERE state='error' AND {ACTIVE2}")
                        res={'ok':True}
                    elif action=='/import_excel':
                        if TASK['running']:raise ValueError('Stop current task first')
                        res={'imported':import_excel(db,ROOT/'RKT_MUSIC_SEARCH_QUEUE.xlsx')}
                    elif action=='/export':res=export_snapshot(db,path.parent)
                    elif action=='/task/start':
                        mode=o['mode'];
                        if mode not in ('download','audit') or selected!=mode or TASK['running']:raise ValueError('Invalid/busy task')
                        if mode=='download' and not db.execute("SELECT 1 FROM stage3_approval WHERE decision='approve'").fetchone():raise ValueError('No approved sources are available. Add an authorized source and rights basis to stage3_approval before starting downloads.')
                        STOP.clear();TASK.update(running=True,mode=mode,message='Выполняется');threading.Thread(target=task_run,args=(mode,o,path),daemon=True).start();res={'ok':True}
                    elif action=='/task/stop':STOP.set();res={'ok':True}
                    else:return self.send({'error':'not found'},404)
                return self.send(res)
            except (ValueError,TypeError,KeyError) as e:return self.send({'error':str(e)},400)
            except Exception as e:return self.send({'error':str(e)},500)
    return ThreadingHTTPServer(('127.0.0.1',port),Handler)

def initialize_database():
    DATA.mkdir(parents=True,exist_ok=True)
    with closing(stage2.connect(DB)):
        pass
    with closing(finder.connect(DB)) as db:
        review.setup(db)
        init(db)
    import stage4
    with closing(stage4.dbopen(DB)):
        pass

def main():
    p=argparse.ArgumentParser();p.add_argument('--open',action='store_true');p.add_argument('--export',action='store_true');a=p.parse_args()
    if not DB.exists():initialize_database()
    with closing(stage3.dbopen(DB)):
        pass
    if a.export:
        with closing(finder.connect(DB)) as db:print(export_snapshot(db));return
    server=make_server()
    try:
        with closing(finder.connect(DB)) as db:
            init(db)
            if not research_queue.enabled(db):sync_approvals(db)
            print('RKT',VERSION,stats(db),flush=True)
        if a.open:webbrowser.open('http://127.0.0.1:8765/')
        server.serve_forever()
    except KeyboardInterrupt:pass
    finally:STOP.set();server.server_close()
if __name__=='__main__':main()
