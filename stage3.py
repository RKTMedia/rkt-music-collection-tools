"""Stage 3: queue and monitor explicitly authorized BitTorrent sources in local qBittorrent."""
import argparse, getpass, hashlib, json, os, re, time, urllib.request, urllib.parse, urllib.error, http.cookiejar, uuid, base64
from pathlib import Path
from common import ROOT, now, connect, csvread, csvbytes, zipread, export
DATA=ROOT/'data_stage3'; VERSION='0.7.0'
FIELDS='topic_id title author size expected_dr approved rights_basis authorized_source'.split()

def dbopen(path):
    db=connect(path);db.executescript('''CREATE TABLE IF NOT EXISTS download_jobs(topic_id TEXT PRIMARY KEY,title TEXT,author TEXT,size TEXT,expected_dr TEXT,rights_basis TEXT NOT NULL,source TEXT NOT NULL,info_hash TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',client_state TEXT,progress REAL,content_path TEXT,error TEXT,updated_at TEXT);
    CREATE TABLE IF NOT EXISTS download_attempts(id INTEGER PRIMARY KEY,topic_id TEXT REFERENCES download_jobs(topic_id),state TEXT,detail TEXT,stamp TEXT);''');return db

def torrent_hash(data):
    # Hash exact original bencoded info dictionary (v1/hybrid only).
    if len(data)>16*1024*1024 or not data.startswith(b'd'):raise ValueError('Invalid torrent')
    def string(i):
        j=data.index(b':',i);n=int(data[i:j]);end=j+1+n
        if n<0 or end>len(data):raise ValueError('Invalid torrent string')
        return data[j+1:end],end
    def skip(i,depth=0):
        if depth>64 or i>=len(data):raise ValueError('Invalid torrent nesting')
        c=data[i:i+1]
        if c==b'i':j=data.index(b'e',i+1);int(data[i+1:j]);return j+1
        if c in (b'd',b'l'):
            i+=1
            while data[i:i+1]!=b'e':
                if c==b'd':_,i=string(i)
                i=skip(i,depth+1)
            return i+1
        return string(i)[1]
    i=1;found=None
    while data[i:i+1]!=b'e':
        key,i=string(i);start=i;i=skip(i)
        if key==b'info':
            if found is not None or data[start:start+1]!=b'd':raise ValueError('Invalid info dictionary')
            found=data[start:i]
    if i+1!=len(data) or found is None:raise ValueError('Invalid torrent structure')
    # pure v2 torrents do not have v1 pieces; intentionally unsupported.
    if b'6:pieces' not in found:raise ValueError('Only v1/hybrid torrents supported')
    return hashlib.sha1(found).hexdigest()

def source_hash(source):
    if source.startswith('magnet:?'):
        q=urllib.parse.parse_qs(urllib.parse.urlsplit(source).query);v={x[9:] for x in q.get('xt',[]) if re.fullmatch(r'urn:btih:(?:[0-9a-f]{40}|[a-z2-7]{32})',x,re.I)}
        hashes={base64.b32decode(x.upper()).hex() if len(x)==32 else x.lower() for x in v}
        if len(hashes)!=1:raise ValueError('Expected one unambiguous v1 BTIH')
        return next(iter(hashes))
    p=Path(source).expanduser().resolve()
    if p.suffix.lower()!='.torrent' or not p.is_file():raise ValueError('Provide an authorized magnet or local .torrent file')
    if p.stat().st_size>16*1024*1024:raise ValueError('Torrent file too large')
    return torrent_hash(p.read_bytes())

class Qbit:
    def __init__(self,base,user="admin",password="REDACTED"):
        u=urllib.parse.urlsplit(base);self.base=base.rstrip('/')
        if u.scheme not in ('http','https') or u.hostname not in ('127.0.0.1','localhost','::1') or u.username or u.password or u.path not in ('','/') or u.query or u.fragment:raise ValueError('Only local qBittorrent WebUI URL supported')
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        # Test a protected read-only endpoint first. Localhost auth exemption
        # does not require a login request or an SID cookie.
        try:
            self.info()
        except urllib.error.HTTPError as exc:
            if exc.code not in (401,403):raise
        else:
            return
        if not password:
            raise RuntimeError('qBittorrent требует авторизацию: включите пропуск аутентификации для localhost или укажите пароль в local_config.json')
        if self.request('/auth/login',{'username':user,'password':password}).strip() not in (b'Ok.',b''):
            raise RuntimeError('qBittorrent login failed: проверьте пароль WebUI')
        # Verify the authenticated session against the same protected endpoint.
        self.info()
    def request(self,path,fields=None,raw=None,ctype=None):
        if fields is not None:raw=urllib.parse.urlencode(fields).encode();ctype='application/x-www-form-urlencoded'
        headers={'Referer':self.base+'/','Origin':self.base}
        if ctype:headers['Content-Type']=ctype
        with self.opener.open(urllib.request.Request(self.base+'/api/v2'+path,data=raw,headers=headers),timeout=30) as r:return r.read()
    def info(self):return {r['hash'].lower():r for r in json.loads(self.request('/torrents/info'))}
    def add(self,source,savepath,category):
        fields={'savepath':str(savepath),'category':category,'autoTMM':'false'}
        if source.startswith('magnet:?'):fields['urls']=source;result=self.request('/torrents/add',fields)
        else:
            boundary='RKT'+uuid.uuid4().hex;chunks=[]
            for k,v in fields.items():chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="torrents"; filename="approved.torrent"\r\nContent-Type: application/x-bittorrent\r\n\r\n'.encode()+Path(source).read_bytes()+b'\r\n');chunks.append(f'--{boundary}--\r\n'.encode());result=self.request('/torrents/add',raw=b''.join(chunks),ctype='multipart/form-data; boundary='+boundary)
        # WebAPI 2.14+ returns a structured result (HTTP 200/202).
        body=result.strip()
        if body==b'Ok.':return
        try:
            reply=json.loads(body)
            if (isinstance(reply,dict) and reply.get('failure_count')==0
                and reply.get('success_count',0)+reply.get('pending_count',0)>0):return
        except (ValueError,TypeError):pass
        # A successful addition is also verifiable by its exact info hash.
        if source_hash(source) in self.info():return
        raise RuntimeError('qBittorrent did not confirm add')

def update(db,tid,state,detail='',client=None):
    client=client or {};old=db.execute('SELECT state FROM download_jobs WHERE topic_id=?',(tid,)).fetchone()[0]
    with db:
        db.execute('UPDATE download_jobs SET state=?,client_state=?,progress=?,content_path=?,error=?,updated_at=? WHERE topic_id=?',(state,client.get('state'),client.get('progress'),client.get('content_path'),detail or None,now(),tid))
        if old!=state or detail:db.execute('INSERT INTO download_attempts(topic_id,state,detail,stamp) VALUES(?,?,?,?)',(tid,state,detail,now()))

def reconcile(db,client):
    info=client.info()
    for r in db.execute('SELECT * FROM download_jobs').fetchall():
        x=info.get(r['info_hash'])
        if x:
            cs=x.get('state','');done=x.get('progress',0)>=1 and x.get('amount_left',1)==0 and cs not in ('error','missingFiles','checkingDL','checkingUP','checkingResumeData','allocating','moving')
            state='complete' if done else ('client_error' if cs in ('error','missingFiles') else 'active')
            update(db,r['topic_id'],state,cs if state=='client_error' else '',x)
        elif r['state'] in ('active','complete','client_error'):update(db,r['topic_id'],'missing','Not present in client; retry explicitly')
    return info

def submit(db,client,savepath,category,stop=None):
    info=reconcile(db,client);submitted=set();blocked={r[0] for r in db.execute("SELECT info_hash FROM download_jobs WHERE state IN ('uncertain','missing','submitted')")}
    for r in db.execute("SELECT * FROM download_jobs WHERE state='pending' AND EXISTS(SELECT 1 FROM stage3_approval a WHERE a.topic_id=download_jobs.topic_id AND a.decision='approve') ORDER BY rowid").fetchall():
        if stop is not None and stop.is_set():break
        tid=r['topic_id'];h=r['info_hash']
        # Do not resubmit a known incomplete magnet from the recovery queue.
        if r['source'].startswith('magnet:') and not urllib.parse.parse_qs(urllib.parse.urlsplit(r['source']).query).get('tr') and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_recovery'").fetchone() and db.execute("SELECT 1 FROM source_recovery WHERE topic_id=? AND state<>'restored'",(tid,)).fetchone():continue
        if h in info or h in submitted or h in blocked:continue
        # Record intent before network action; an ambiguous response is never automatically retried.
        try:
            if source_hash(r['source'])!=h:raise ValueError('Source hash changed')
        except Exception as e:update(db,tid,'error',type(e).__name__);continue
        update(db,tid,'submitted')
        try:
            client.add(r['source'],savepath,category);submitted.add(h)
            for other in db.execute("SELECT topic_id FROM download_jobs WHERE info_hash=? AND state='pending'",(h,)).fetchall():update(db,other[0],'submitted')
        except urllib.error.HTTPError as e:
            if e.code in (409,415):
                # Explicit per-item rejection: check for an already-present hash.
                found=reconcile(db,client)
                if h in found:info.update(found);continue
                update(db,tid,'error',f'HTTP {e.code}');continue
            update(db,tid,'uncertain',f'HTTP {e.code}');raise RuntimeError(f'qBittorrent HTTP {e.code}; sync before explicit retry') from None
        except Exception as e:
            update(db,tid,'uncertain',str(e));raise RuntimeError('Submission uncertain: '+str(e)) from None
    if submitted:time.sleep(2)
    reconcile(db,client)



def submit_verified(db,client,tid,savepath,category):
    """Submit one locally verified, already approved source. No duplicate adds."""
    r=db.execute("""SELECT j.* FROM download_jobs j JOIN stage3_approval a USING(topic_id)
        JOIN source_recovery s USING(topic_id) WHERE j.topic_id=? AND a.decision='approve'
        AND trim(a.rights_basis)<>'' AND s.state='restored'""",(tid,)).fetchone()
    if not r:raise ValueError('Source is not approved and restored')
    h=r['info_hash'];current=client.info().get(h)
    if current is not None:
        cs=current.get('state','');done=current.get('progress',0)>=1 and current.get('amount_left',1)==0 and cs not in ('error','missingFiles','checkingDL','checkingUP','checkingResumeData','allocating','moving')
        state='complete' if done else ('client_error' if cs in ('error','missingFiles') else 'active')
        update(db,tid,state,cs if state=='client_error' else '',current);return {'state':state}
    if r['state']!='pending':return {'state':r['state']}
    try:
        if source_hash(r['source'])!=h:raise ValueError('Source hash changed')
    except Exception as e:
        update(db,tid,'error',str(e));return {'state':'error','detail':str(e)}
    update(db,tid,'submitted')
    try:client.add(r['source'],savepath,category)
    except Exception as e:
        # If add reached the client, the exact hash resolves ambiguous responses.
        try:current=client.info().get(h)
        except Exception:current=None
        if current is not None:
            update(db,tid,'active','',current);return {'state':'active'}
        if isinstance(e,urllib.error.HTTPError) and e.code in (409,415):
            update(db,tid,'error',f'HTTP {e.code}');return {'state':'error','detail':f'HTTP {e.code}'}
        update(db,tid,'uncertain',str(e));return {'state':'uncertain','detail':str(e)}
    return {'state':'submitted'}
