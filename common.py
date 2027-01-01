"""Local shared helpers for RKT stages 3 and 4."""
import csv, io, json, os, sqlite3, tempfile, zipfile, re, unicodedata
from datetime import datetime, timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def norm(s): return ' '.join(re.findall(r'\w+', ''.join(c for c in unicodedata.normalize('NFKD',str(s or '').casefold()) if not unicodedata.combining(c))))
def csvread(raw): return list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig')),delimiter=';'))
def csvbytes(rows,fields):
    out=io.StringIO(); w=csv.DictWriter(out,fieldnames=fields,delimiter=';',extrasaction='ignore');w.writeheader();w.writerows(rows);return out.getvalue().encode('utf-8-sig')
def connect(path):
    path.parent.mkdir(parents=True,exist_ok=True);db=sqlite3.connect(path,timeout=30);db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON');db.execute('PRAGMA journal_mode=WAL');return db
def zipread(path,names):
    with zipfile.ZipFile(path) as z:return {n:csvread(z.read(n+'.csv')) for n in names}
def export(db,path,queries,manifest):
    path.parent.mkdir(parents=True,exist_ok=True); fd,tmp=tempfile.mkstemp(dir=path.parent,suffix='.zip');os.close(fd)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for name,sql in queries.items():
                c=db.execute(sql);z.writestr(name+'.csv',csvbytes((dict(r) for r in c),[d[0] for d in c.description]))
            z.writestr('manifest.json',json.dumps(dict(manifest,exported_at=now()),ensure_ascii=False,indent=2))
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
