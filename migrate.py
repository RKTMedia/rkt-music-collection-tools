"""One-time migration from preserved Stage 1, analytical, and Stage 2 snapshots."""
import argparse,sqlite3
from pathlib import Path
import finder,stage2,stage3,stage4
from contextlib import closing

def copy_tables(db,src,tables):
    with closing(sqlite3.connect(src)) as s:
        for name in tables:
            schema=s.execute('select sql from sqlite_master where type=\'table\' and name=?',(name,)).fetchone()[0]
            if not db.execute('select 1 from sqlite_master where name=?',(name,)).fetchone():db.execute(schema)
            rows=s.execute(f'SELECT * FROM "{name}"').fetchall()
            if rows:db.executemany(f'INSERT INTO "{name}" VALUES ({",".join("?" for _ in rows[0])})',rows)

def migrate(out,source,analysis,details):
    if out.exists():raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True)
    try:
        with closing(sqlite3.connect(source)) as s,closing(sqlite3.connect(out)) as d:s.backup(d)
        with closing(finder.connect(out)) as db:
            with db:
                copy_tables(db,analysis,['targets','group_reviews','decisions','track_queries','research_manifest'])
                copy_tables(db,details,['jobs','links','details','attempts','delivery'])
        with closing(stage3.dbopen(out)):pass
        with closing(stage4.dbopen(out)):pass
        from app import init,verify
        with closing(finder.connect(out)) as db:init(db);print(verify(db))
    except BaseException:
        out.unlink(missing_ok=True);raise

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('source',type=Path);p.add_argument('analysis',type=Path);p.add_argument('details',type=Path);p.add_argument('--out',type=Path,default=Path('data/rkt.sqlite3'));a=p.parse_args();migrate(a.out,a.source,a.analysis,a.details)
