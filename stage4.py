"""Read-only local audio audit; approximate dynamic range, not official TT DR."""
import argparse, hashlib, json, math, os, re, shutil, subprocess, tempfile, threading, zipfile
from pathlib import Path
from collections import defaultdict
import numpy as np
from common import ROOT, now, norm, connect, zipread, export
DATA=ROOT/'data_stage4'; VERSION='0.8.0'; ALGORITHM='pcm-f64-v1'
EXT={'.flac','.wav','.aiff','.aif','.alac','.m4a','.ape','.wv','.mp3','.aac','.ogg','.opus','.dsf','.dff','.wma'}
LOSSLESS={'flac','alac','ape','wavpack','pcm_s16le','pcm_s24le','pcm_s32le','pcm_s16be','pcm_s24be','pcm_s32be','pcm_f32le','pcm_f64le','tta','tak'}

def dbopen(path):
    db=connect(path);db.executescript('''CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY,size INTEGER,mtime_ns INTEGER,algorithm TEXT,state TEXT,error TEXT,codec TEXT,sample_rate INTEGER,bits INTEGER,channels INTEGER,duration REAL,artist TEXT,album TEXT,title TEXT,track TEXT,disc TEXT,tags_json TEXT,pcm_sha256 TEXT,dr_est REAL,peak_dbfs REAL,rms_dbfs REAL,clipped_samples INTEGER,fp TEXT,flags TEXT,checked_at TEXT);
    CREATE TABLE IF NOT EXISTS scan_members(root TEXT,path TEXT REFERENCES files(path),PRIMARY KEY(root,path));
    CREATE TABLE IF NOT EXISTS comparisons(topic_id TEXT,track_id TEXT,path TEXT REFERENCES files(path),expected_track TEXT,expected_dr REAL,measured_dr_est REAL,delta REAL,state TEXT,PRIMARY KEY(topic_id,track_id,path));
    CREATE TABLE IF NOT EXISTS coverage(topic_id TEXT,track_id TEXT,artist TEXT,track TEXT,state TEXT,matched_count INTEGER,PRIMARY KEY(topic_id,track_id));''');return db

def run(cmd,timeout=120):return subprocess.run(cmd,capture_output=True,check=True,timeout=timeout)
def num(v,typ=float):
    try:return typ(v)
    except (ValueError,TypeError):return None

def dbfs(v):return round(20*math.log10(v),2) if v>0 else None

def measure(path,ffmpeg,sr,ch,timeout):
    # Decode original channel count/rate. f64 preserves ordinary <=32-bit integer PCM.
    # Hash includes sampling rate and channel count to avoid format collisions.
    h=hashlib.sha256(f'{ALGORITHM}:{sr}:{ch}:'.encode());energies=[];peaks=[];total=np.zeros(ch);maxabs=np.zeros(ch);frames=0;clipped=0
    block=sr*3*ch*8
    if not 1<=ch<=32 or not 1<=sr<=768000:raise ValueError('Unsupported stream geometry')
    with tempfile.TemporaryFile() as err:
        proc=subprocess.Popen([ffmpeg,'-nostdin','-v','error','-xerror','-err_detect','explode','-i',str(path),'-map','0:a:0','-vn','-sn','-dn','-c:a','pcm_f64le','-f','f64le','pipe:1'],stdout=subprocess.PIPE,stderr=err)
        expired=threading.Event()
        def stop():expired.set();proc.kill()
        timer=threading.Timer(timeout,stop);timer.daemon=True;timer.start()
        try:
            while True:
                raw=proc.stdout.read(block)
                if not raw:break
                if len(raw)%(ch*8):raise ValueError('Incomplete PCM frame')
                h.update(raw);v=np.frombuffer(raw,dtype='<f8').reshape(-1,ch)
                if not np.isfinite(v).all():raise ValueError('Non-finite PCM samples')
                sq=np.sum(v*v,axis=0);p=np.max(np.abs(v),axis=0);n=len(v);frames+=n;total+=sq;maxabs=np.maximum(maxabs,p);clipped+=int(np.count_nonzero(np.abs(v)>=0.99999))
                # Include only full three-second blocks, or a single short recording.
                if n==sr*3 or not energies:energies.append(sq/n);peaks.append(p)
            rc=proc.wait()
            if expired.is_set():raise TimeoutError('Decode timed out')
            if rc:raise ValueError('Decoder reported an error')
        finally:
            timer.cancel()
            if proc.poll() is None:proc.kill();proc.wait()
            proc.stdout.close()
    if not frames:raise ValueError('No decoded audio')
    e=np.array(energies);pk=np.array(peaks);k=max(1,math.ceil(len(e)*0.2));loud=np.mean(np.sort(e,axis=0)[-k:],axis=0);peak2=np.sort(pk,axis=0)[-min(2,len(pk))];valid=(loud>0)&(peak2>0)
    # TT-like proxy, not calibrated/validated against official meter.
    proxy=float(np.mean(20*np.log10(peak2[valid]/np.sqrt(loud[valid])))) if valid.any() else None
    return dict(pcm_sha256=h.hexdigest(),dr_est=round(proxy,2) if proxy is not None else None,peak_dbfs=dbfs(float(maxabs.max())),rms_dbfs=dbfs(float(np.sqrt(total.sum()/(frames*ch)))),clipped_samples=clipped,decoded_duration=frames/sr)

def inspect(path,ffmpeg,ffprobe,fpcalc,timeout):
    info=json.loads(run([ffprobe,'-v','error','-select_streams','a','-show_streams','-show_format','-of','json',str(path)]).stdout)
    a=info.get('streams',[])
    if not a:raise ValueError('No audio stream')
    a=a[0];fmt=info.get('format',{});tags={str(k).lower():str(v) for d in (fmt.get('tags',{}),a.get('tags',{})) for k,v in d.items()};codec=a.get('codec_name','');sr=int(a['sample_rate']);ch=int(a['channels']);bits=num(a.get('bits_per_raw_sample'),int) or num(a.get('bits_per_sample'),int) or None
    flags=[]
    if codec not in LOSSLESS:flags.append('non_lossless_or_unsupported_codec')
    if path.suffix.lower() in ('.dsf','.dff'):flags.append('DSD_outside_target')
    if not all(tags.get(k) for k in ('artist','album','title')):flags.append('missing_tags')
    if path.with_suffix('.cue').exists():flags.append('cue_present_review_track_split')
    if not tags.get('track'):flags.append('missing_track_number')
    m=measure(path,ffmpeg,sr,ch,timeout)
    if m['clipped_samples']:flags.append('samples_near_full_scale_not_proof_of_clipping')
    if m['dr_est'] is not None and m['dr_est']<11:flags.append('low_dr_proxy_review')
    fp=''
    if fpcalc:
        try:fp=json.loads(run([fpcalc,'-json','-length','120',str(path)],120).stdout).get('fingerprint','')
        except Exception:flags.append('fingerprint_unavailable')
    return dict(codec=codec,sample_rate=sr,bits=bits,channels=ch,duration=round(m.pop('decoded_duration'),3),artist=tags.get('artist',''),album=tags.get('album',''),title=tags.get('title',''),track=tags.get('track',''),disc=tags.get('disc',''),tags_json=json.dumps(tags,ensure_ascii=False),fp=fp,flags='; '.join(flags),**m)

def scan(db,roots,ffmpeg,ffprobe,fpcalc,timeout,force=False,stop=None):
    for root in roots:
        root=root.resolve()
        if not root.is_dir():raise ValueError('Directory does not exist: '+str(root))
        discovered=[]
        def walk_error(exc):raise exc
        for base,dirs,files in os.walk(root,onerror=walk_error,followlinks=False):
            dirs[:]=[d for d in dirs if not Path(base,d).is_symlink()]
            for f in files:
                p=Path(base,f)
                if p.suffix.lower() in EXT and not p.is_symlink():discovered.append(p)
        with db:db.execute('DELETE FROM scan_members WHERE root=?',(str(root),))
        for p in sorted(discovered):
            if stop is not None and stop.is_set():return
            key=str(p)
            try:st=p.stat()
            except OSError as e:
                print('skipped vanished file',key,flush=True);continue
            old=db.execute('SELECT * FROM files WHERE path=?',(key,)).fetchone();algo=ALGORITHM+(':fp' if fpcalc else '')
            if not force and old and old['state']=='ok' and (old['size'],old['mtime_ns'],old['algorithm'])==(st.st_size,st.st_mtime_ns,algo):
                with db:db.execute('INSERT OR IGNORE INTO scan_members VALUES(?,?)',(str(root),key))
                continue
            try:
                data=inspect(p,ffmpeg,ffprobe,fpcalc,timeout);after=p.stat()
                if (st.st_size,st.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError('File changed during scan')
                state='ok';error=''
            except Exception as e:data={};state='error';error=str(e)[:1000]
            values=dict(path=key,size=st.st_size,mtime_ns=st.st_mtime_ns,algorithm=algo,state=state,error=error,checked_at=now(),**data)
            with db:
                # Avoid stale metrics on failed rescans; preserve FK by UPDATE, not REPLACE.
                cols=[r[1] for r in db.execute('PRAGMA table_info(files)')];db.execute('INSERT INTO files(path) VALUES(?) ON CONFLICT(path) DO NOTHING',(key,));db.execute('UPDATE files SET '+','.join(c+'=?' for c in cols if c!='path')+' WHERE path=?',[values.get(c) for c in cols if c!='path']+[key]);db.execute('INSERT OR IGNORE INTO scan_members VALUES(?,?)',(str(root),key))
            print(state,key,flush=True)

