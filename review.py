"""Persistent revision of search metadata. Legacy queries and hits are read-only."""
import json, re, unicodedata, zipfile, os, tempfile
from urllib.parse import urlsplit, parse_qs
from finder import FIELDS, TRACK_FIELDS, clean, norm, now, query_url, csv_bytes
VERSION='0.5.2'
REVISION='v051-recovery'
MAX_PAGES=10

def words(s):
    s=unicodedata.normalize('NFKC',s or '')
    s=''.join(''.join(x for x in unicodedata.normalize('NFD',c) if not unicodedata.combining(x)) if 'LATIN' in unicodedata.name(c,'') else c for c in s)
    s=re.sub(r"['’]",'',s)
    return clean(re.sub(r'[^\w]+',' ',s,flags=re.UNICODE))

# Remove edition information, not meaningful title words or years (e.g. Van Halen 1984).
META=re.compile(r'\b(?:remaster(?:ed)?|reissue|deluxe|anniversary|collector.s edition|special edition|original motion picture soundtrack|original soundtrack|soundtrack|ost|(?:maxi[ -]?)?single|official (?:music |psychedelic )?video|music video|lyrics?|flac|lossless|hi[ -]res|sacd|dvd|blu[ -]ray|vinyl|cd|lp|disc \d+|издание|переиздание|кандидат|релиз уточнить|идентифицировать)\b',re.I)
NOISY=re.compile(r'\b(?:remaster(?:ed)?|reissue|deluxe|anniversary|edition|soundtrack|ost|single|official|video|disc \d+|dvd|cd|lp|flac|кандидат|релиз|идентифицировать|саундтрек|аудиофрагмент|неофициальн\w*|фрагмент)\b',re.I)

def titles(s):
    s=clean(s)
    if not s:return []
    # Parentheses may contain an actual alternate title. Keep it separately, never concatenate.
    extras=[x.strip() for x in re.findall(r'\(([^()]*)\)|\[([^\[\]]*)\]',s) for x in x if x.strip()]
    main=re.sub(r'\([^()]*\)|\[[^\[\]]*\]',' ',s)
    main=re.split(r'\s+[—–]\s+',main,maxsplit=1)[0]
    parts=re.split(r'\s+/\s+',main)+[x for x in extras if not NOISY.search(x) and not re.fullmatch(r'\d{4}',x)]
    out=[]
    for p in parts:
        p=words(META.sub(' ',p))
        if p and p.casefold() not in {x.casefold() for x in out}:out.append(p)
    return out

def variants(row):
    a=words(re.sub(r'\([^()]*\)',' ',row['artist'] or ''))
    album=titles(row['album']); track=titles(row['track']); original=words(row['query'])
    out=[]; seen=set()
    def add(q,kind):
        q=clean(q); k=norm(q)
        if not q or len(q)<3 or len(q)>110 or len(q.split())>14 or k in seen:return
        seen.add(k);out.append((q,kind))
    def pair(name):
        if not a or norm(name).startswith(norm(a)+' ') or norm(name)==norm(a):return name
        return a+' '+name
    for n in album[:3]:add(pair(n),'album')
    # A track-specific lookup is independent of album results.
    for n in track[:2]:
        if album and norm(n) in {'main theme','main title','intro','theme','opening theme'}:continue
        add(pair(n),'track')
    # Preserve user-supplied query if not obviously edition-heavy; useful for soundtracks and corrected artists.
    old=clean(row['query']); oldclean=words(META.sub(' ',old))
    if row['catalog'] and words(row['catalog']):
        oldclean=clean(re.sub(r'(?<!\w)'+re.escape(words(row['catalog']))+r'(?!\w)',' ',oldclean,flags=re.I))
    if oldclean and len(oldclean.split())<=9 and not re.search(r'\b(?:19|20)\d{2}\b.*\b\d{4,}\b',oldclean):
        # Avoid concatenating the two known album names in the original query.
        if not (len(album)>1 and all(norm(n) in norm(oldclean) for n in album[:2])):add(oldclean,'source')
    # Compact fallback: preserve significant title words, not an unrestricted artist-only search.
    for n in (album or track)[:2]:
        significant=[w for w in n.split() if w.casefold() not in {'the','a','an','of','in','on','and','for','to','with','at'}]
        if significant and len(significant)<len(n.split()):add(pair(' '.join(significant)),'compact')
        elif len(significant)>3:add(pair(' '.join(significant[:3])),'compact')
    if len(out)<2 and (album or track):
        n=(album or track)[0]
        if len(a.split())>1 and len(n.split())>=2:add(a.split()[-1]+' '+n,'short_artist')
        elif len(n.split())>=2 and len(n)>=12:add(n,'title_only')
    if not out:add(original or a,'source')
    return out[:7]

def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS review_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS review_jobs(jid INTEGER PRIMARY KEY,qkey TEXT UNIQUE NOT NULL,query TEXT NOT NULL,priority INTEGER NOT NULL,position INTEGER NOT NULL,state TEXT NOT NULL DEFAULT 'pending',offset INTEGER NOT NULL DEFAULT 0,pages INTEGER NOT NULL DEFAULT 0,total INTEGER,failures INTEGER NOT NULL DEFAULT 0,error TEXT,checked_at TEXT);
    CREATE TABLE IF NOT EXISTS review_links(track_id TEXT NOT NULL,jid INTEGER NOT NULL REFERENCES review_jobs(jid),kind TEXT NOT NULL,PRIMARY KEY(track_id,jid));
    CREATE TABLE IF NOT EXISTS review_hits(jid INTEGER NOT NULL REFERENCES review_jobs(jid),topic_id TEXT NOT NULL,title TEXT,category TEXT,author TEXT,size TEXT,seeds TEXT,leechers TEXT,downloads TEXT,published TEXT,topic_url TEXT,checked_at TEXT NOT NULL,PRIMARY KEY(jid,topic_id));
    CREATE TABLE IF NOT EXISTS review_attempts(aid INTEGER PRIMARY KEY,jid INTEGER NOT NULL REFERENCES review_jobs(jid),offset INTEGER NOT NULL,state TEXT NOT NULL,detail TEXT,stamp TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS review_pages(jid INTEGER NOT NULL REFERENCES review_jobs(jid),offset INTEGER NOT NULL,count INTEGER NOT NULL,PRIMARY KEY(jid,offset));
    ''')
    # Rebuild mappings idempotently if XLSX has changed; completed jobs are retained.
    with db:
        # Keep prior associations and recovery links as historical evidence.
        # Repeated setup must not remove them.
        for row in db.execute('SELECT * FROM tracks ORDER BY position').fetchall():
            for i,(q,kind) in enumerate(variants(row)):
                db.execute('INSERT OR IGNORE INTO review_jobs(qkey,query,priority,position) VALUES (?,?,?,?)',(norm(q),q,i,row['position']))
                jid=db.execute('SELECT jid FROM review_jobs WHERE qkey=?',(norm(q),)).fetchone()[0]
                db.execute('INSERT OR IGNORE INTO review_links VALUES (?,?,?)',(row['id'],jid,kind))
                db.execute('UPDATE review_jobs SET priority=min(priority,?),position=min(position,?) WHERE jid=?',(i,row['position'],jid))
        db.execute('INSERT OR REPLACE INTO review_meta VALUES (?,?)',('revision',REVISION))
    from recovery_migration import apply
    # Tests and independent databases without the snapshot use the normal queue.
    # A shipped plan must only be applied to its matching collection.
    if db.execute("SELECT 1 FROM tracks WHERE id LIKE 'RKT-%' LIMIT 1").fetchone(): apply(db)
    else: apply(db, __import__('pathlib').Path('/__rkt_no_plan__'))

ACTIVE="jid IN (SELECT l.jid FROM review_links l LEFT JOIN recovery_scope s ON s.track_id=l.track_id WHERE COALESCE(s.scope,'search')!='skip' AND (COALESCE(s.scope,'search')!='original_soundtrack' OR l.kind LIKE 'recovery:%'))"
HISTORICAL='jid IN (SELECT jid FROM review_links)'

def active(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_stage1_runtime'").fetchone():
        return 'jid IN (SELECT jid FROM research_stage1_runtime)'
    return ACTIVE
def stats(db):
    counts={r[0]:r[1] for r in db.execute(f'SELECT state,count(*) FROM review_jobs WHERE {active(db)} GROUP BY state')}
    return dict(counts,total=sum(counts.values()),tracks=db.execute('SELECT count(*) FROM tracks').fetchone()[0])

def next_job(db):
    r=db.execute(f"SELECT * FROM review_jobs WHERE {active(db)} AND state='pending' ORDER BY priority,position,jid LIMIT 1").fetchone()
    return dict(jid=r['jid'],query=r['query'],offset=r['offset'],url=query_url(r['query'],r['offset']),stats=stats(db)) if r else dict(url=None,stats=stats(db))

def get_job(db,obj):
    r=db.execute(f'SELECT * FROM review_jobs WHERE jid=? AND {active(db)}',(obj['jid'],)).fetchone()
    if not r:raise ValueError('Unknown job')
    return r

def record_failure(db,obj):
    r=get_job(db,obj)
    if r['state']!='pending' or r['offset']!=obj['offset']:return {'duplicate':True}
    reason=str(obj.get('reason','unknown'))[:1500]
    # First failure is deferred for this run; no endless loop. Explicit retry requeues it.
    with db:
        db.execute('INSERT INTO review_attempts(jid,offset,state,detail,stamp) VALUES (?,?,?,?,?)',(r['jid'],r['offset'],'error',reason,now()))
        db.execute("UPDATE review_jobs SET state='error',failures=failures+1,error=?,checked_at=? WHERE jid=?",(reason,now(),r['jid']))
    return {'ok':True}

def retry_errors(db):
    with db:db.execute(f"UPDATE review_jobs SET state='pending' WHERE {active(db)} AND state='error'")

def capture(db,obj):
    r=get_job(db,obj); jid=r['jid']; offset=obj['offset']
    if r['state']!='pending' or r['offset']!=offset:return {'duplicate':True}
    if obj.get('schema')!=2 or obj.get('query')!=r['query'] or type(offset) is not int:raise ValueError('Snapshot does not match job')
    u=urlsplit(obj['url']); p=parse_qs(u.query)
    if (u.scheme,u.netloc,u.path)!=('https','rutracker.org','/forum/tracker.php') or p.get('nm')!=[r['query']] or int(p.get('start',['0'])[0])!=offset:raise ValueError('Snapshot URL does not match job')
    total=obj.get('total'); nxt=obj.get('nextOffset')
    if total is not None and (type(total) is not int or total<0):raise ValueError('Invalid total')
    if nxt is not None and (type(nxt) is not int or nxt<=offset or nxt>100000):raise ValueError('Invalid next page')
    hits={}
    for row in obj['hits']:
        h={k:clean(row.get(k)) for k in FIELDS}; tid=h['topic_id']
        if not tid.isdigit() or not h['title'] or h['topic_url']!=f'https://rutracker.org/forum/viewtopic.php?t={tid}':raise ValueError('Invalid topic')
        hits[tid]=h
    if not hits and not (offset==0 and total==0 and nxt is None):raise ValueError('Unconfirmed empty page')
    if total is not None and len(hits)>total:raise ValueError('Invalid result count')
    stamp=now()
    with db:
        for h in hits.values():db.execute(f"INSERT OR REPLACE INTO review_hits(jid,{','.join(FIELDS)},checked_at) VALUES ({','.join('?' for _ in range(len(FIELDS)+2))})",[jid]+[h[k] for k in FIELDS]+[stamp])
        db.execute('INSERT INTO review_pages VALUES (?,?,?)',(jid,offset,len(hits)))
        count=db.execute('SELECT count(*) FROM review_hits WHERE jid=?',(jid,)).fetchone()[0]; pages=r['pages']+1
        expected=total if total is not None else r['total']
        if not hits:state='empty';err=None
        elif expected is not None and count==expected:state=('partial' if expected>=500 else 'found');err='Search result cap' if expected>=500 else None
        elif nxt is not None and pages<MAX_PAGES:state='pending';err=None
        else:state='partial';err='Page limit' if nxt is not None else 'Completeness not confirmed'
        db.execute('UPDATE review_jobs SET state=?,offset=?,pages=?,total=?,error=?,checked_at=? WHERE jid=?',(state,nxt if state=='pending' else offset,pages,expected,err,stamp,jid))
        db.execute('INSERT INTO review_attempts(jid,offset,state,detail,stamp) VALUES (?,?,?,?,?)',(jid,offset,state,json.dumps({'hits':len(hits),'total':total,'next':nxt}),stamp))
    return dict(state=state,count=count,pages=pages)

TRACK_REPORT='''SELECT t.id,t.artist,t.track,t.album, count(j.jid) AS variants,
 sum(CASE WHEN j.state='empty' THEN 1 ELSE 0 END) AS empty_queries,
 CASE WHEN s.scope='skip' THEN 'excluded_by_user'
 WHEN count(j.jid)=0 THEN 'needs_review'
 WHEN sum(CASE WHEN j.state='pending' THEN 1 ELSE 0 END)>0 THEN 'pending'
 WHEN sum(CASE WHEN j.state='error' THEN 1 ELSE 0 END)=count(j.jid) THEN 'error'
 WHEN sum(CASE WHEN j.state IN ('partial','error') THEN 1 ELSE 0 END)>0 THEN 'partial'
 WHEN sum(CASE WHEN j.state='found' THEN 1 ELSE 0 END)>0 THEN 'found'
 ELSE 'not_found' END AS state,
 (SELECT count(DISTINCT h.topic_id) FROM review_links l2 JOIN review_hits h USING(jid) WHERE l2.track_id=t.id AND (COALESCE(s.scope,'search')!='original_soundtrack' OR l2.kind LIKE 'recovery:%')) AS candidates, COALESCE(s.scope,'search') AS scope
 FROM tracks t LEFT JOIN recovery_scope s ON s.track_id=t.id LEFT JOIN review_links l ON l.track_id=t.id AND (COALESCE(s.scope,'search')!='original_soundtrack' OR l.kind LIKE 'recovery:%') LEFT JOIN review_jobs j USING(jid) GROUP BY t.id ORDER BY t.position'''

def export_review(db,data):
    data.mkdir(parents=True,exist_ok=True); dest=data/'RKT_SEARCH_EXPORT.zip'
    tables={
      'queue.csv':'SELECT '+','.join(TRACK_FIELDS)+',qid FROM tracks ORDER BY position',
      'queries.csv':f'SELECT * FROM review_jobs WHERE {HISTORICAL} ORDER BY priority,position,jid',
      'query_links.csv':'SELECT * FROM review_links ORDER BY track_id,jid',
      'results.csv':f'SELECT j.query,h.* FROM review_jobs j JOIN review_hits h USING(jid) WHERE j.{HISTORICAL} ORDER BY jid,topic_id',
      'topics.csv':f'SELECT h.* FROM review_hits h WHERE h.jid IN (SELECT jid FROM review_links) AND h.jid=(SELECT min(h2.jid) FROM review_hits h2 WHERE h2.topic_id=h.topic_id AND h2.jid IN (SELECT jid FROM review_links)) ORDER BY h.topic_id',
      'search_attempts.csv':f'SELECT * FROM review_attempts WHERE {HISTORICAL} ORDER BY aid',
      'track_status.csv':TRACK_REPORT,
      'recovery_scope.csv':'SELECT * FROM recovery_scope ORDER BY track_id',
      'active_queries.csv':f'SELECT * FROM review_jobs WHERE {active(db)} ORDER BY priority,position,jid',
      'not_found.csv':f"SELECT * FROM ({TRACK_REPORT}) WHERE state='not_found'",
      'errors.csv':f"SELECT * FROM review_jobs WHERE {active(db)} AND state IN ('error','partial')",
      'legacy_queries.csv':'SELECT * FROM queries',
      'legacy_results.csv':'SELECT q.query,h.* FROM queries q JOIN hits h USING(qid)'}
    fd,tmp=tempfile.mkstemp(suffix='.zip',dir=data);os.close(fd)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for name,sql in tables.items():
                cur=db.execute(sql);z.writestr(name,csv_bytes(cur,[d[0] for d in cur.description]))
            z.writestr('manifest.json',json.dumps({'version':VERSION,'revision':REVISION,'exported_at':now(),'stats':stats(db),'note':'Search metadata only. Candidate hits are not verified matches. Legacy snapshots retained. recovery_scope.csv distinguishes exclusions and original score hypotheses from exact requested recordings. not_found means all planned queries returned zero. partial includes errors or incomplete pagination.'},ensure_ascii=False,indent=2))
        os.replace(tmp,dest)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
