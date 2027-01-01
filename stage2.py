"""RKT Music Finder Stage 2: local, review-approved edition metadata collection."""
import argparse,csv,io,json,re,sqlite3,zipfile,os,tempfile,unicodedata,time
from pathlib import Path
from datetime import datetime,timezone
from collections import defaultdict,Counter
from http.server import HTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlsplit,parse_qs
ROOT=Path(__file__).resolve().parent
DATA=ROOT/'data_stage2'
VERSION='0.6.1'
DECISIONS={'investigate','candidate','alternative'}

def now():return datetime.now(timezone.utc).isoformat(timespec='seconds')
def norm(s):return ' '.join(re.findall(r'\w+', ''.join(c for c in unicodedata.normalize('NFKD',str(s or '').casefold()) if not unicodedata.combining(c))))
def url(t):return 'https://rutracker.org/forum/viewtopic.php?t='+t
def readcsv(raw):return list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig')),delimiter=';'))
def csvdata(rows,fields):
    out=io.StringIO();w=csv.DictWriter(out,fieldnames=fields,delimiter=';',extrasaction='ignore');w.writeheader();w.writerows(rows);return out.getvalue().encode('utf-8-sig')
def load_source(path):
    with zipfile.ZipFile(path) as z:
        return {n:readcsv(z.read(n+'.csv')) for n in ('queue','topics','results','query_links')}
def prefilter(s):
    tracks={r['id']:r for r in s['queue']};topics={r['topic_id']:r for r in s['topics']};links=defaultdict(set)
    for r in s['query_links']:links[r['jid']].add(r['track_id'])
    pairs=set()
    for r in s['results']:
        for tid in links[r['jid']]:pairs.add((tid,r['topic_id']))
    for tid,topic in sorted(pairs):
        if tid not in tracks or topic not in topics:continue
        t=tracks[tid];h=topics[topic];title=norm(h['title']);cat=norm(h['category']);joined=title+' '+cat
        a=norm(t['artist']); album=norm(re.sub(r'\([^)]*\)|\[[^]]*\]',' ',t['album']));track=norm(re.sub(r'\([^)]*\)|\[[^]]*\]',' ',t['track']))
        def contains(x):return bool(x) and (' '+x+' ') in (' '+title+' ')
        artist=contains(a);match=contains(album) or contains(track)
        audio=bool(re.search(r'\b(flac|alac|ape|wav|wv|lossless|sacd|hi res|mp3|vinyl|lp)\b|оцифровк|музык',joined))
        video=bool(re.search(r'\b(hdtv|hdtvrip|mkv|bdrip|web dl|1080p|2160p)\b|видео|кино|автоспорт|хоккей|политологи|саундбанк|сэмплер',cat+' '+title))
        lossy=bool(re.search(r'\b(mp3|lossy|aac)\b',joined)) and not bool(re.search(r'\b(flac|alac|ape|wav|wv|lossless)\b',joined))
        if video:decision,reason='exclude','Видео / нецелевой раздел'
        elif lossy:decision,reason='exclude','Lossy'
        elif audio and artist and match:decision,reason='candidate','Аудио, совпадение исполнителя и названия; мастеринг не проверен'
        elif audio and artist:decision,reason='investigate','Совпадает исполнитель; проверить альбом/сборник'
        else:decision,reason='review','Недостаточно признаков; ручная проверка'
        yield dict(track_id=tid,topic_id=topic,decision=decision,reason=reason,approved='0',artist=t['artist'],track=t['track'],album=t['album'],desired_catalog=t['catalog'],desired_dr=t['dr_track'],title=h['title'],category=h['category'],author=h['author'],size=h['size'],topic_url=h['topic_url'])
FIELDS='track_id topic_id decision reason approved artist track album desired_catalog desired_dr title category author size topic_url'.split()
def connect(path):
    db=sqlite3.connect(path);db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON');db.execute('PRAGMA journal_mode=WAL')
    db.executescript('''CREATE TABLE IF NOT EXISTS jobs(topic_id TEXT PRIMARY KEY,title TEXT,category TEXT,author TEXT,size TEXT,state TEXT NOT NULL DEFAULT 'pending',error TEXT,checked_at TEXT);
    CREATE TABLE IF NOT EXISTS links(track_id TEXT,topic_id TEXT REFERENCES jobs(topic_id),decision TEXT,reason TEXT,artist TEXT,track TEXT,album TEXT,desired_catalog TEXT,desired_dr TEXT,PRIMARY KEY(track_id,topic_id));
    CREATE TABLE IF NOT EXISTS details(topic_id TEXT PRIMARY KEY REFERENCES jobs(topic_id),title TEXT,author TEXT,metadata_json TEXT,tracklist TEXT,dr_album INTEGER,dr_tracks_json TEXT,dr_log TEXT,eac_log TEXT,external_refs_json TEXT,spoilers_json TEXT,notes TEXT,checked_at TEXT);
    CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,topic_id TEXT REFERENCES jobs(topic_id),state TEXT,detail TEXT,stamp TEXT);
    CREATE TABLE IF NOT EXISTS delivery(topic_id TEXT PRIMARY KEY REFERENCES jobs(topic_id),topic_url TEXT,download_url TEXT,magnet_uri TEXT,info_hash TEXT,total_size TEXT,torrent_status TEXT,seeders INTEGER,leechers INTEGER,file_list_text TEXT,file_list_state TEXT,link_state TEXT,checked_at TEXT);''')
    # Additive migration: retain existing details and revisit previously collected topics once.
    with db:
        db.execute("UPDATE jobs SET state='pending' WHERE state IN ('collected','partial') AND NOT EXISTS (SELECT 1 FROM delivery WHERE delivery.topic_id=jobs.topic_id)")
    return db

def ingest(db,source,selection):
    tracks={r['id']:r for r in source['queue']};topics={r['topic_id']:r for r in source['topics']}; count=0
    rows=readcsv(Path(selection).read_bytes())
    with db:
        for r in rows:
            if r.get('approved','').strip().lower() not in ('1','yes','true','да'):continue
            if r.get('decision') not in DECISIONS:raise ValueError('Недопустимый статус одобренной строки: '+str(r))
            tid=r['track_id'];topic=r['topic_id']
            if tid not in tracks or topic not in topics or not topic.isdigit():raise ValueError('ID отсутствует в Stage 1')
            t=tracks[tid];h=topics[topic]
            db.execute('INSERT OR IGNORE INTO jobs(topic_id,title,category,author,size) VALUES(?,?,?,?,?)',(topic,h['title'],h['category'],h['author'],h['size']))
            db.execute('INSERT OR REPLACE INTO links VALUES(?,?,?,?,?,?,?,?,?)',(tid,topic,r['decision'],r.get('reason',''),t['artist'],t['track'],t['album'],t['catalog'],t['dr_track']));count+=1
    return count

def stats(db):return dict(db.execute('SELECT state,count(*) FROM jobs GROUP BY state').fetchall())
def next_job(db):
    r=db.execute("SELECT topic_id,title FROM jobs WHERE state='pending' ORDER BY rowid LIMIT 1").fetchone()
    return dict(topic_id=r['topic_id'],title=r['title'],url=url(r['topic_id']),stats=stats(db)) if r else dict(url=None,stats=stats(db))
def job(db,tid):
    r=db.execute('SELECT * FROM jobs WHERE topic_id=?',(tid,)).fetchone()
    if not r:raise ValueError('Неизвестная тема')
    return r

def defer(db,o):
    tid=o['topic_id'];r=job(db,tid)
    if r['state']!='pending':return {'duplicate':True}
    reason=str(o.get('reason','unknown'))[:1500]
    with db:
        db.execute("UPDATE jobs SET state='error',error=?,checked_at=? WHERE topic_id=?",(reason,now(),tid));db.execute('INSERT INTO attempts(topic_id,state,detail,stamp) VALUES(?,?,?,?)',(tid,'error',reason,now()))
    return {'ok':True}

def parse_dr(log):
    m=re.findall(r'Official\s+DR\s+value\s*:\s*DR\s*(\d{1,2})\b',log,re.I)
    rows=[]
    for line in log.splitlines():
        x=re.match(r'^\s*DR(\d{1,2})\s+([+-]?[\d.]+\s+dB|over)\s+([+-]?[\d.]+\s+dB)\s+(\d+:\d{2}(?::\d{2})?)\s+(.+)$',line,re.I)
        if x:rows.append(dict(zip(('dr','peak','rms','duration','track'),x.groups())))
    vals={int(v) for v in m};return next(iter(vals)) if len(vals)==1 else None,rows

def delivery_fields(o,tid):
    d=o.get('delivery',{})
    if not isinstance(d,dict):raise ValueError('Неверные метаданные загрузки')
    def field(key,limit=200):
        val=d.get(key,'')
        if not isinstance(val,str):raise ValueError('Неверное поле '+key)
        return val[:limit]
    dl=field('download_url',500);mag=field('magnet_uri',32768);h=field('info_hash',64)
    if len(d.get('magnet_uri',''))>32768:raise ValueError('Magnet too long')
    if dl and dl!='https://rutracker.org/forum/dl.php?t='+tid:raise ValueError('Ссылка загрузки не соответствует теме')
    if h and not re.fullmatch(r'[0-9a-f]{40}',h):raise ValueError('Некорректный info_hash')
    if mag or h:
        from stage3 import source_hash
        if not mag.startswith('magnet:?') or not h or source_hash(mag)!=h:raise ValueError('Некорректная magnet-ссылка')
    ls=field('link_state') or 'not_found';fs=field('file_list_state') or 'not_loaded'
    if ls not in ('found','not_found','ambiguous_magnet') or fs not in ('present','not_loaded','truncated'):raise ValueError('Некорректный статус метаданных')
    if ls=='found' and not (dl or mag) or ls=='not_found' and (dl or mag) or ls=='ambiguous_magnet' and mag:raise ValueError('Несогласованный статус ссылки')
    def count(k):
        v=field(k,20);return int(v) if re.fullmatch(r'[0-9]{1,9}',v) else None
    files=field('file_list_text',100000)
    if fs=='not_loaded' and files:raise ValueError('Несогласованный статус списка файлов')
    return (tid,url(tid),dl,mag,h,field('total_size'),field('torrent_status'),count('seeders'),count('leechers'),files,fs,ls,now())

def capture(db,o,refresh=False,on_finish=None):
    tid=o['topic_id'];r=job(db,tid)
    if not refresh and r['state']!='pending':return {'duplicate':True}
    u=urlsplit(o['url']);q=parse_qs(u.query)
    if o.get('schema')!=2 or (u.scheme,u.netloc,u.path)!=('https','rutracker.org','/forum/viewtopic.php') or q.get('t')!=[tid] or q.get('start',['0'])!=['0']:raise ValueError('Снимок не соответствует теме')
    if not o.get('title') or not o.get('post_confirmed'):raise ValueError('Первый пост не подтверждён')
    meta=o.get('metadata',{});tracklist=o.get('tracklist','');dr=o.get('dr_log','');eac=o.get('eac_log','');spoilers=o.get('spoilers',[]);refs=o.get('external_refs',[])
    if not isinstance(meta,dict) or not all(isinstance(v,str) for v in (tracklist,dr,eac)) or not isinstance(spoilers,list) or not isinstance(refs,list):raise ValueError('Неверные поля')
    delivery=delivery_fields(o,tid)
    dr_album,dr_tracks=parse_dr(dr); notes=[]
    if not dr:notes.append('DR-лог отсутствует или не извлечён')
    elif dr_album is None:notes.append('DR альбома не подтверждён или неоднозначен')
    if not tracklist:notes.append('Трек-лист не извлечён')
    if o.get('truncated'):notes.append('Часть текста превышает лимит')
    if not meta:notes.append('Структурированные сведения не найдены')
    state='partial' if o.get('truncated') or not (meta or tracklist or dr or eac) else 'collected'
    stamp=now();j=lambda v:json.dumps(v,ensure_ascii=False)
    with db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='card_evidence' AND type='table'").fetchone():
            raw=o.get('raw_post_text','');evidence=o.get('spoiler_evidence',[])
            if not isinstance(raw,str) or not isinstance(evidence,list):raise ValueError('Invalid card evidence')
            db.execute('INSERT OR REPLACE INTO card_evidence VALUES(?,?,?,?)',(tid,raw[:180000],j(evidence)[:900000] if len(j(evidence))<=900000 else '[]',stamp))
        db.execute('INSERT OR REPLACE INTO delivery VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',delivery)
        db.execute('INSERT OR REPLACE INTO details VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(tid,o['title'],o.get('author') or r['author'],j(meta),tracklist,dr_album,j(dr_tracks),dr,eac,j(refs),j(spoilers),'; '.join(notes),stamp))
        db.execute('UPDATE jobs SET state=?,error=NULL,checked_at=? WHERE topic_id=?',(state,stamp,tid));db.execute('INSERT INTO attempts(topic_id,state,detail,stamp) VALUES(?,?,?,?)',(tid,state,'; '.join(notes),stamp))
        if on_finish is not None:on_finish(state)
    return {'state':state}

def export(db,data):
    data.mkdir(exist_ok=True,parents=True);fd,tmp=tempfile.mkstemp(dir=data,suffix='.zip');os.close(fd)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for name,sql in {'jobs':'SELECT * FROM jobs','links':'SELECT * FROM links','details':'SELECT * FROM details','delivery':'SELECT * FROM delivery','attempts':'SELECT * FROM attempts','errors':"SELECT * FROM jobs WHERE state IN ('error','partial')"}.items():
                c=db.execute(sql);z.writestr(name+'.csv',csvdata([dict(r) for r in c],[d[0] for d in c.description]))
            dr=[]
            for r in db.execute('SELECT topic_id,dr_tracks_json FROM details'):
                for x in json.loads(r['dr_tracks_json']):dr.append(dict(topic_id=r['topic_id'],**x))
            z.writestr('dr_tracks.csv',csvdata(dr,['topic_id','dr','peak','rms','duration','track']))
            z.writestr('manifest.json',json.dumps(dict(version=VERSION,stage=2,exported_at=now(),stats=stats(db),delivery_stats=dict(db.execute('SELECT link_state,count(*) FROM delivery GROUP BY link_state').fetchall()),note='Metadata as reported by posters; DR not independently measured. Links only, no files downloaded. Magnet URI retained as rendered.'),ensure_ascii=False,indent=2))
        os.replace(tmp,data/'RKT_STAGE2_EXPORT.zip')
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

