"""Durable, low-priority automatic memory capture after committed graph turns.

No tool execution, independent inference slot, or duplicate copy of user text.
Explicit remember requests retain synchronous behavior.
"""
import asyncio
import json
import re
import time
from contextlib import asynccontextmanager, closing, suppress

import memory_context
import memory_episodes
import memory_store
import workspace_store

VERSION=1
IDLE_GRACE=1.0
POLL=.15
CAPTURE_TIMEOUT=30.0
EPISODE_IDLE_INTERVAL=5.0


def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS memory_capture_jobs (
        message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
        assistant_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        run_id TEXT REFERENCES analysis_runs(id) ON DELETE SET NULL,
        model TEXT NOT NULL,context INTEGER NOT NULL,output_tokens INTEGER NOT NULL,
        revision INTEGER NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL)''')
    c.execute('CREATE INDEX IF NOT EXISTS memory_capture_queue ON memory_capture_jobs(state,created,message_id)')


def defer(req,mode):
    return mode=='auto' and not re.match(r'^\s*(please\s+)?remember\b',req.content,re.I)


def enqueue(c,req,cid,user_mid,assistant_mid,run_id,revision):
    now=time.time()
    c.execute('''INSERT OR IGNORE INTO memory_capture_jobs
        (message_id,assistant_id,conversation_id,project_id,run_id,model,context,output_tokens,revision,state,created,updated)
        VALUES (?,?,?,?,?,?,?,?,?,'queued',?,?)''',
        (user_mid,assistant_mid,cid,workspace_store.key(req.project_id),run_id,req.model,req.context,req.output_tokens,revision,now,now))


def recover(c):
    # Extraction is read-only until the atomic completion transaction.
    c.execute("UPDATE memory_capture_jobs SET state='queued',updated=? WHERE state='running'",(time.time(),))


def priority(gateway):
    if gateway['chat_requests']:return True
    with closing(gateway['db']()) as c:
        if c.execute("SELECT 1 FROM analysis_runs WHERE state IN ('queued','running') LIMIT 1").fetchone():return True
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='developer_tasks'").fetchone():
            if c.execute("SELECT 1 FROM developer_tasks WHERE state IN ('queued','running') LIMIT 1").fetchone():return True
    return False


def source(c,job):
    # Source and target must still exist and belong to this project.
    row=c.execute('''SELECT u.content FROM messages u JOIN messages a ON a.id=?
        JOIN project_conversations p ON p.conversation_id=u.conversation_id
        WHERE u.id=? AND u.role='user' AND a.role='assistant'
          AND a.conversation_id=u.conversation_id AND u.conversation_id=? AND p.project_id=?''',
        (job['assistant_id'],job['message_id'],job['conversation_id'],job['project_id'])).fetchone()
    return row[0] if row else None


def current(c,job):
    return (source(c,job) is not None and memory_context.policy(c,job['project_id'])=='auto'
            and memory_store.epoch(c,job['project_id'])==job['revision'])


def finish(c,job,status,pending=None):
    """Complete job and evidence updates atomically with memory writes."""
    row=c.execute("SELECT * FROM memory_capture_jobs WHERE message_id=? AND state='running'",(job['message_id'],)).fetchone()
    if row is None:return
    job=dict(row)
    saved=[];metrics={};elapsed=0;warnings=[]
    if not current(c,job):
        status='skipped'
        warnings=['Automatic capture skipped because the source or project memory changed.']
    elif status=='completed' and pending is not None:
        saved=memory_store.capture(c,job['project_id'],job['conversation_id'],job['message_id'],
                                   pending['items'],source(c,job),pending['revision'])
        if saved:
            # A successful job may be followed by newer committed turns that
            # froze the same revision while automatic capture was deferred.
            # Move only those queued jobs forward atomically with this
            # automatic write. Manual edits/clears or a synchronous remember
            # still invalidate stale jobs; older sources cannot overwrite a
            # later correction.
            c.execute("""UPDATE memory_capture_jobs SET revision=?,updated=?
                         WHERE project_id=? AND state='queued' AND revision=? AND message_id>?""",
                      (memory_store.epoch(c,job['project_id']),time.time(),job['project_id'],job['revision'],job['message_id']))
        metrics=pending['metrics'];elapsed=pending['maintenance_s'];warnings=pending['warnings']
        if warnings and not saved:status='skipped'
    elif status=='failed':
        warnings=['Deferred automatic memory capture could not be completed. Your answer is unaffected.']
    update={'saved':[{'id':m['id'],'key':m['key'],'text':m['text']} for m in saved],
            'capture_s':elapsed,'capture_metrics':metrics,'capture_status':status}
    evidence_row=c.execute('SELECT evidence FROM research_evidence WHERE message_id=?',(job['assistant_id'],)).fetchone()
    if evidence_row:
        evidence=json.loads(evidence_row[0]);memory=evidence.setdefault('memory',{})
        memory.update(update);memory.setdefault('warnings',[]).extend(warnings)
        payload=json.dumps(evidence,ensure_ascii=False)
        c.execute('UPDATE research_evidence SET evidence=? WHERE message_id=?',(payload,job['assistant_id']))
        if job['run_id']:
            c.execute('''UPDATE analysis_runs SET evidence_json=?,updated=? WHERE id=? AND project_id=?
                AND EXISTS (SELECT 1 FROM run_commits WHERE run_id=analysis_runs.id AND message_id=?)''',
                (payload,time.time(),job['run_id'],job['project_id'],job['assistant_id']))
    c.execute('UPDATE memory_capture_jobs SET state=?,updated=? WHERE message_id=?',(status,time.time(),job['message_id']))


def requeue(gateway,job):
    with closing(gateway['db']()) as c,c:
        c.execute("UPDATE memory_capture_jobs SET state='queued',updated=? WHERE message_id=? AND state='running'",
                  (time.time(),job['message_id']))


async def run_one(gateway):
    if gateway['lock'].locked() or priority(gateway):return False
    with closing(gateway['db']()) as c,c:
        row=c.execute("SELECT * FROM memory_capture_jobs WHERE state='queued' ORDER BY created,message_id LIMIT 1").fetchone()
        if row is None:return False
        job=dict(row)
        if not c.execute("UPDATE memory_capture_jobs SET state='running',updated=? WHERE message_id=? AND state='queued'",
                         (time.time(),job['message_id'])).rowcount:return False
        if not current(c,job):
            finish(c,job,'skipped')
            return True
        content=source(c,job)
    task=None
    try:
        # On this event loop no await separates the idle check and lock acquisition.
        async with gateway['lock']:
            if priority(gateway):
                requeue(gateway,job);return False
            req=gateway['Chat'](model=job['model'],content=content,project_id=job['project_id'],
                                conversation_id=job['conversation_id'],context=job['context'],output_tokens=job['output_tokens'])
            task=asyncio.create_task(memory_context.candidates(gateway,req,job['revision'],job['message_id']))
            deadline=time.monotonic()+CAPTURE_TIMEOUT
            while not task.done():
                await asyncio.wait({task},timeout=POLL)
                if priority(gateway):
                    task.cancel()
                    with suppress(asyncio.CancelledError,Exception):await task
                    requeue(gateway,job)
                    return False
                if not task.done() and time.monotonic()>=deadline:
                    task.cancel()
                    with suppress(asyncio.CancelledError,Exception):await task
                    # The optional model extraction timed out; an exact,
                    # unambiguous correction can still be resolved locally
                    # from the original user source and prior memory.
                    with closing(gateway['db']()) as c,c:
                        items=memory_context.deterministic_candidates(c,req,job['message_id']) if current(c,job) else []
                        if items:
                            finish(c,job,'completed',{'items':items,'revision':job['revision'],
                                'metrics':{},'maintenance_s':CAPTURE_TIMEOUT,
                                'warnings':['Model-based memory extraction timed out. Explicit grounded corrections were resolved locally.']})
                        else:finish(c,job,'failed')
                    return True
            pending=task.result()
            with closing(gateway['db']()) as c,c:finish(c,job,'completed',pending)
            return True
    except asyncio.CancelledError:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError,Exception):await task
        requeue(gateway,job)
        raise
    except Exception:
        with closing(gateway['db']()) as c,c:finish(c,job,'failed')
        return True


async def idle_episode_batch(gateway):
    # This private CPU embedding call does not acquire the generation lock.
    # Interactive work preempts further indexing; the local service may
    # finish an already-dispatched small batch even after HTTP cancellation.
    task=asyncio.create_task(memory_episodes.backfill_one(gateway))
    try:
        while not task.done():
            await asyncio.wait({task},timeout=POLL)
            if gateway['lock'].locked() or priority(gateway):
                return False
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError,Exception):await task


async def worker(gateway):
    idle_since=None;next_episode=0.0
    while True:
        if gateway['lock'].locked() or priority(gateway):
            idle_since=None
        else:
            if idle_since is None:idle_since=time.monotonic()
            if time.monotonic()-idle_since>=IDLE_GRACE:
                captured=await run_one(gateway)
                if not captured and time.monotonic()>=next_episode and not gateway['lock'].locked() and not priority(gateway):
                    await idle_episode_batch(gateway)
                    next_episode=time.monotonic()+EPISODE_IDLE_INTERVAL
        await asyncio.sleep(POLL)


def install(app,gateway):
    previous=app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            with closing(gateway['db']()) as c,c:recover(c)
            task=asyncio.create_task(worker(gateway))
            try:yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):await task
    app.router.lifespan_context=lifespan
