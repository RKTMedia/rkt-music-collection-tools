"""Final research card queue: independent resume state, historical evidence retained."""
import json
import stage2
from finder import now

ACTIVE="EXISTS(SELECT 1 FROM final_stage3_cards c JOIN stage2_approval a USING(track_id,topic_id) WHERE c.topic_id=final_stage3_jobs.topic_id AND a.decision IN ('candidate','investigate','alternative'))"


def enabled(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='final_stage3_jobs'").fetchone())


def stats(db):
    return dict(db.execute(f'SELECT state,count(*) FROM final_stage3_jobs WHERE {ACTIVE} GROUP BY state'))


def next_job(db):
    r=db.execute(f"SELECT topic_id,title FROM final_stage3_jobs WHERE {ACTIVE} AND state='pending_verification' ORDER BY CASE card_state WHEN 'partial' THEN 0 ELSE 1 END,priority,topic_id LIMIT 1").fetchone()
    return dict(topic_id=r['topic_id'],title=r['title'],url=stage2.url(r['topic_id']),stats=stats(db)) if r else dict(url=None,stats=stats(db))


def get(db,o):
    r=db.execute(f'SELECT * FROM final_stage3_jobs WHERE topic_id=? AND {ACTIVE}',(o['topic_id'],)).fetchone()
    if not r:raise ValueError('Тема не входит в итоговую очередь Stage 3')
    return r


def set_state(db,tid,state):
    db.execute('UPDATE final_stage3_jobs SET state=? WHERE topic_id=?',(state,tid))
    db.execute('UPDATE final_stage3_cards SET state=? WHERE topic_id=?',(state,tid))


def capture(db,o):
    r=get(db,o);tid=r['topic_id']
    if r['state']!='pending_verification':return {'duplicate':True}
    # Preserve the old snapshot even if a refreshed card has lost a spoiler or DR log.
    old={}
    for t in ('jobs','details','card_evidence','delivery'):
        row=db.execute(f'SELECT * FROM {t} WHERE topic_id=?',(tid,)).fetchone()
        old[t]=dict(row) if row else None
    # stage2.capture validates the payload and calls finish inside its transaction;
    # evidence and queue state commit atomically.
    def finish(state):
        previous=old['details'] or {};current=dict(db.execute('SELECT * FROM details WHERE topic_id=?',(tid,)).fetchone())
        olddelivery=old['delivery'] or {};newdelivery=dict(db.execute('SELECT * FROM delivery WHERE topic_id=?',(tid,)).fetchone())
        # Do not replace better historical evidence by incomplete refresh data.
        degraded=(old['jobs']['state']=='collected' and state=='partial') or any(previous.get(k) and not current.get(k) for k in ('dr_log','eac_log','tracklist')) or (previous.get('dr_album') is not None and current.get('dr_album') is None) or (olddelivery.get('file_list_state')=='present' and newdelivery.get('file_list_state')!='present')
        if degraded:
            for table,record in old.items():
                if record:
                    cols=list(record);db.execute(f'UPDATE {table} SET '+','.join(f'{k}=?' for k in cols if k!='topic_id')+' WHERE topic_id=?',[record[k] for k in cols if k!='topic_id']+[tid])
        db.execute('INSERT INTO research_stage3_captures(topic_id,stamp,state,payload_json,previous_json,applied) VALUES(?,?,?,?,?,?)',(tid,now(),state,json.dumps(o,ensure_ascii=False),json.dumps(old,ensure_ascii=False),int(not degraded)))
        set_state(db,tid,state)
    return stage2.capture(db,o,refresh=True,on_finish=finish)


def defer(db,o):
    r=get(db,o)
    if r['state']!='pending_verification':return {'duplicate':True}
    with db:
        set_state(db,r['topic_id'],'error')
        db.execute('INSERT INTO attempts(topic_id,state,detail,stamp) VALUES(?,?,?,?)',(r['topic_id'],'error',str(o.get('reason','unknown'))[:1500],now()))
    return {'ok':True}


def retry(db):
    with db:
        db.execute("UPDATE final_stage3_cards SET state='pending_verification' WHERE topic_id IN (SELECT topic_id FROM final_stage3_jobs WHERE state='error')")
        db.execute("UPDATE final_stage3_jobs SET state='pending_verification' WHERE state='error'")
