#!/usr/bin/env python3
"""Read an XLSX search queue, archive search metadata, export for manual review."""
import argparse
import csv
import io
import json
import logging
import re
import sqlite3
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, parse_qs

ROOT = Path(__file__).resolve().parent
BASE = 'https://rutracker.org/forum/tracker.php'
LOG = logging.getLogger('finder')
VERSION = '0.5.2'
FIELDS = ('topic_id','title','category','author','size','seeds','leechers','downloads','published','topic_url')
TRACK_FIELDS = ('id','artist','track','album','edition_year','catalog','mastering','dr_track','dr_album','format','grade','status','query','alternative')
HEADERS = ('ID','Исполнитель','Композиция / версия','Альбом / сингл','Год издания','Каталожный номер','Издание / мастеринг','DR трека','DR альбома','Формат','Уровень проверки','Статус','Поисковый запрос','Альтернативный пресс')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def clean(x):
    return ' '.join(str(x if x is not None else '').split())


def norm(x):
    return clean(x).casefold()


def query_url(q, offset=0):
    return BASE + '?' + urlencode({'nm':q, **({'start':offset} if offset else {})})


def read_queue(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb['Очередь'] if 'Очередь' in wb.sheetnames else wb.active
        rows = ws.iter_rows(values_only=True)
        idx = {clean(v): i for i,v in enumerate(next(rows))}
        missing = [v for v in HEADERS[:13] if v not in idx]
        if missing:
            raise ValueError('Нет столбцов: ' + ', '.join(missing))
        out = []
        for row in rows:
            d = {k: clean(row[idx[h]]) if h in idx and idx[h] < len(row) else '' for k,h in zip(TRACK_FIELDS,HEADERS)}
            if not d['id']:
                continue
            # Existing query is the source of truth. No guessed alternative queries.
            out.append(d)
        if len({d['id'] for d in out}) != len(out):
            raise ValueError('В очереди повторяются ID.')
        return out
    finally:
        wb.close()


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript('''
    CREATE TABLE IF NOT EXISTS queries(qid INTEGER PRIMARY KEY, qkey TEXT UNIQUE NOT NULL,
        query TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', checked_at TEXT,
        pages INTEGER DEFAULT 0, expected INTEGER, error TEXT, last_attempt TEXT);
    CREATE TABLE IF NOT EXISTS tracks(id TEXT PRIMARY KEY, artist TEXT, track TEXT, album TEXT,
        edition_year TEXT, catalog TEXT, mastering TEXT, dr_track TEXT, dr_album TEXT,
        format TEXT, grade TEXT, status TEXT, query TEXT, alternative TEXT,
        qid INTEGER REFERENCES queries(qid), position INTEGER);
    CREATE TABLE IF NOT EXISTS hits(qid INTEGER NOT NULL REFERENCES queries(qid),
        topic_id TEXT NOT NULL, title TEXT, category TEXT, author TEXT, size TEXT,
        seeds TEXT, leechers TEXT, downloads TEXT, published TEXT, topic_url TEXT,
        checked_at TEXT NOT NULL, PRIMARY KEY(qid,topic_id));
    ''')
    return db


def import_queue(db, rows):
    with db:
        db.execute('DELETE FROM tracks')
        for pos,d in enumerate(rows):
            qid = None
            if d['query']:
                db.execute('INSERT OR IGNORE INTO queries(qkey,query) VALUES (?,?)',(norm(d['query']),d['query']))
                qid = db.execute('SELECT qid FROM queries WHERE qkey=?',(norm(d['query']),)).fetchone()[0]
            db.execute(f"INSERT INTO tracks({','.join(TRACK_FIELDS)},qid,position) VALUES ({','.join('?' for _ in range(len(TRACK_FIELDS)+2))})", [d[k] for k in TRACK_FIELDS]+[qid,pos])


def save_result(db,qid,hits,state,pages,total,error=None):
    stamp=now()
    with db:
        # Only a completed scan replaces the previous snapshot. Partial attempts add evidence.
        if state in ('done','empty'):
            db.execute('DELETE FROM hits WHERE qid=?',(qid,))
        for h in hits.values():
            db.execute(f"INSERT OR REPLACE INTO hits(qid,{','.join(FIELDS)},checked_at) VALUES ({','.join('?' for _ in range(len(FIELDS)+2))})",[qid]+[h[k] for k in FIELDS]+[stamp])
        db.execute('UPDATE queries SET state=?,checked_at=?,pages=?,expected=?,error=?,last_attempt=? WHERE qid=?',(state,stamp,pages,total,error,stamp,qid))


def csv_bytes(rows,headers):
    buf=io.StringIO(newline=''); w=csv.writer(buf,delimiter=';'); w.writerow(headers)
    for row in rows:
        # Defend spreadsheet readers against formula injection from remote titles.
        w.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v for v in row])
    return buf.getvalue().encode('utf-8-sig')


def export(db,args):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_meta'").fetchone():
        from review import setup, export_review
        setup(db); export_review(db,args.data); return
    dest=args.data/'RKT_SEARCH_EXPORT.zip'
    active='SELECT DISTINCT qid FROM tracks WHERE qid IS NOT NULL'
    tables={
        'queue.csv': db.execute('SELECT '+','.join(TRACK_FIELDS)+',qid FROM tracks ORDER BY position'),
        'queries.csv': db.execute(f'SELECT qid,query,state,checked_at,pages,expected,error,(SELECT count(*) FROM hits h WHERE h.qid=q.qid) AS captured FROM queries q WHERE qid IN ({active}) ORDER BY qid'),
        'results.csv': db.execute(f'SELECT q.query,h.* FROM queries q JOIN hits h USING(qid) WHERE q.qid IN ({active}) ORDER BY q.qid,h.title'),
    }
    with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED) as z:
        for name,cur in tables.items(): z.writestr(name,csv_bytes(cur.fetchall(),[d[0] for d in cur.description]))
        z.writestr('manifest.json',json.dumps({'exported_at':now(),'source':'search listings only','encoding':'UTF-8 BOM','delimiter':';','note':'Partial/error queries can contain older snapshots. No audio or credentials.'},ensure_ascii=False,indent=2))
    print('Выгрузка:',dest)



def ingest(db, path):
    obj=json.loads(path.read_text(encoding='utf-8-sig'))
    if obj.get('schema') != 1: raise ValueError('Неизвестный формат снимка')
    u=urlsplit(obj['url']); params=parse_qs(u.query)
    if u.scheme!='https' or u.netloc!='rutracker.org' or u.path!='/forum/tracker.php': raise ValueError('Не страница поиска')
    query=clean(obj['query']); offset=obj['offset']; total=obj['total']
    if not query or type(offset) is not int or offset<0 or (total is not None and (type(total) is not int or total<0)): raise ValueError('Некорректные поля снимка')
    if params.get('nm') and norm(params['nm'][0])!=norm(query): raise ValueError('Запрос не соответствует URL')
    q=db.execute('SELECT qid FROM queries WHERE qkey=? AND qid IN (SELECT qid FROM tracks)',(norm(query),)).fetchone()
    if not q: raise ValueError('Запрос отсутствует в текущей очереди: '+query)
    hits={}
    for row in obj['hits']:
        h={k:clean(row[k]) for k in FIELDS}; tid=h['topic_id']
        if not tid.isdigit() or not h['title'] or h['topic_url']!=f'https://rutracker.org/forum/viewtopic.php?t={tid}': raise ValueError('Некорректная запись темы')
        hits[tid]=h
    if not hits and total!=0: raise ValueError('Пустой снимок без подтверждения нулевой выдачи')
    if total is not None and len(hits)>total: raise ValueError('Число строк больше заявленного итога')
    # Only a full first-page capture may replace an existing snapshot. Multi-page imports merge, explicitly partial.
    full=offset==0 and total is not None and len(hits)==total
    state=('done' if hits else 'empty') if full else 'partial'
    save_result(db,q['qid'],hits,state,1,total,None if full else 'Снимок страницы; полнота всей выдачи не подтверждена')
    return query,len(hits),state


def make_queue(db, data):
    import html
    rows=db.execute("SELECT q.query,q.state,count(t.id) n FROM queries q JOIN tracks t USING(qid) GROUP BY q.qid ORDER BY min(t.position)").fetchall()
    dest=data/'search_queue.html'
    esc=html.escape
    lines=['<!doctype html><html lang="ru"><meta charset="utf-8"><title>RKT Music Finder</title><style>body{font:16px system-ui;max-width:1000px;margin:2em auto}td,th{padding:8px;text-align:left;border-bottom:1px solid #ccc}a{color:#1760a8}</style><h1>Очередь поиска RKT</h1><p>Открывайте нужные страницы вручную. Снимайте видимые результаты кнопкой расширения. После импорта обновите этот файл.</p><table><tr><th>Запрос</th><th>Треков</th><th>Статус</th></tr>']
    for r in rows:
        lines.append(f'<tr><td><a target="_blank" rel="noopener noreferrer" href="{esc(query_url(r[0]),quote=True)}">{esc(r[0])}</a></td><td>{r[2]}</td><td>{esc(r[1])}</td></tr>')
    dest.write_text('\n'.join(lines+['</table></html>']),encoding='utf-8'); print('Очередь:',dest)


