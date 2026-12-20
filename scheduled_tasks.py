"""Persistent scheduled analysis requests; no independent inference or write path."""
import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager, closing, suppress
from datetime import date as Date, datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

import workspace_store


PENDING = ('pending', 'waiting_provider', 'retrying')
ACTIVE = {*PENDING, 'queued', 'running', 'awaiting_approval'}
LOG = logging.getLogger(__name__)


def schema(c):
    c.execute("""CREATE TABLE IF NOT EXISTS scheduled_tasks (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        title TEXT NOT NULL, prompt TEXT NOT NULL, model TEXT NOT NULL, schedule_json TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)),
        next_run_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
    c.execute("""CREATE INDEX IF NOT EXISTS scheduled_tasks_due
        ON scheduled_tasks(enabled,deleted,next_run_at)""")
    c.execute("""CREATE TABLE IF NOT EXISTS scheduled_task_occurrences (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES scheduled_tasks(id) ON DELETE CASCADE,
        due_at REAL NOT NULL, request_key TEXT NOT NULL UNIQUE, request_json TEXT NOT NULL,
        status TEXT NOT NULL, error TEXT, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL,
        skipped_count INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL,
        UNIQUE(task_id,due_at))""")
    c.execute("""CREATE INDEX IF NOT EXISTS scheduled_task_occurrences_retry
        ON scheduled_task_occurrences(status,next_attempt_at)""")


class Schedule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['once', 'daily', 'weekly']
    timezone: str = Field(min_length=1, max_length=100)
    time: str = Field(pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
    date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    weekday: int | None = Field(default=None, ge=0, le=6, strict=True)

    @model_validator(mode='after')
    def valid_shape(self):
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError('Use a valid IANA time zone, e.g. Europe/London.') from None
        if self.kind == 'once':
            if self.date is None or self.weekday is not None:
                raise ValueError('A one-off schedule requires a date and no weekday.')
            try:
                day = Date.fromisoformat(self.date)
                if local_slot(self, day) is None:
                    raise ValueError('That local time does not exist because of a clock change.')
            except OverflowError:
                raise ValueError('Date is outside the supported range.') from None
        elif self.date is not None or (self.kind == 'weekly') != (self.weekday is not None):
            raise ValueError('Daily requires neither date nor weekday; weekly requires a weekday only.')
        return self


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    project_id: str | None = None
    title: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=20000)
    model: str = Field(min_length=1, max_length=150)
    schedule: Schedule
    enabled: bool = Field(default=True, strict=True)


class TaskPatch(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    title: str | None = Field(default=None, min_length=1, max_length=120)
    prompt: str | None = Field(default=None, min_length=1, max_length=20000)
    model: str | None = Field(default=None, min_length=1, max_length=150)
    schedule: Schedule | None = None
    enabled: bool | None = Field(default=None, strict=True)

    @model_validator(mode='after')
    def no_nulls(self):
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError('Task fields cannot be null.')
        return self


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request: str = Field(min_length=1, max_length=20000)
    timezone: str = Field(min_length=1, max_length=100)
    project_id: str | None = None
    model: str = Field(min_length=1, max_length=150)


def local_slot(schedule, day):
    """Resolve one wall-clock slot. First fold on overlap; skip non-existent times."""
    hour, minute = map(int, schedule.time.split(':'))
    naive = datetime(day.year, day.month, day.day, hour, minute)
    zone = ZoneInfo(schedule.timezone)
    try:
        utc = naive.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) != naive:
            return None
        return utc.timestamp()
    except (OverflowError, OSError):
        return None


def next_due(schedule, after):
    """Return earliest valid occurrence strictly after an epoch-second cursor."""
    if schedule.kind == 'once':
        slot = local_slot(schedule, Date.fromisoformat(schedule.date))
        return slot if slot is not None and slot > after else None
    day = datetime.fromtimestamp(after, ZoneInfo(schedule.timezone)).date()
    # Two weeks cover one skipped weekly slot at a daylight-saving transition.
    for offset in range(15):
        candidate = day + timedelta(days=offset)
        if schedule.kind == 'weekly' and candidate.weekday() != schedule.weekday:
            continue
        slot = local_slot(schedule, candidate)
        if slot is not None and slot > after:
            return slot
    raise ValueError('No valid occurrence within the next two weeks.')


def future_due(schedule, now):
    try:
        due = next_due(schedule, now)
    except (ValueError, OverflowError, OSError):
        raise HTTPException(422, 'The requested schedule cannot be calculated.') from None
    if due is None:
        raise HTTPException(422, 'Choose a one-off time in the future.')
    return due


def coalesce_due(schedule, first, now):
    """Latest distinct due slot, number omitted before it, and next future slot."""
    latest, skipped = first, 0
    following = next_due(schedule, latest)
    while following is not None and following <= now:
        latest, skipped = following, skipped + 1
        following = next_due(schedule, latest)
    return latest, skipped, following


WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')
CLOCK = r'(?:[0-9]{1,2}(?::[0-9]{2})?\s*(?:am|pm)|[0-9]{1,2}:[0-9]{2})'
PHRASE = (r'(?:(?P<recurring>every\s+(?:day|'+ '|'.join(WEEKDAYS) +
          r')|daily)|(?P<relative>today|tomorrow)|on\s+(?P<day>\d{4}-\d{2}-\d{2}))\s+at\s+(?P<clock>'+CLOCK+
          r')|in\s+(?P<amount>[1-9][0-9]{0,3})\s+(?P<unit>minutes?|hours?)')
PREFIX = re.compile(r'^\s*(?:please\s+)?(?P<when>'+PHRASE+r')\s*[,;:]?\s+(?P<prompt>.+?)\s*$', re.I | re.S)
SUFFIX = re.compile(r'^\s*(?P<prompt>.+?)\s+(?P<when>'+PHRASE+r')\s*[.!]?\s*$', re.I | re.S)


def draft_task(req, now=None):
    """Recognize a small, explicit grammar and return a reviewable draft only."""
    now = time.time() if now is None else now
    try:
        zone = ZoneInfo(req.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, 'Choose a valid IANA time zone.') from None
    matched = PREFIX.fullmatch(req.request) or SUFFIX.fullmatch(req.request)
    if not matched:
        raise HTTPException(422, 'Try “Summarize my project every day at 9am”, “Every Monday at 09:00, review the project”, or “Tomorrow at 10am, summarize the news”.')
    prompt = matched['prompt'].strip(' ,;:')
    if not prompt or re.search(PHRASE, prompt, re.I):
        raise HTTPException(422, 'Provide one task and one unambiguous schedule.')
    local_day = datetime.fromtimestamp(now, zone).date()
    values = {'timezone': req.timezone}
    if matched['amount']:
        duration = timedelta(**{'minutes' if matched['unit'].lower().startswith('minute') else 'hours': int(matched['amount'])})
        target = datetime.fromtimestamp(now, timezone.utc) + duration
        # Round up to the next minute; the task never runs before the requested delay.
        target = (target + timedelta(seconds=59, microseconds=999999)).replace(second=0, microsecond=0).astimezone(zone)
        values.update(kind='once', date=target.date().isoformat(), time=target.strftime('%H:%M'))
    else:
        clock = matched['clock'].lower().replace(' ', '')
        try:
            fmt = ('%I:%M%p' if ':' in clock else '%I%p') if clock.endswith(('am','pm')) else '%H:%M'
            values['time'] = datetime.strptime(clock, fmt).strftime('%H:%M')
        except ValueError:
            raise HTTPException(422, 'Provide a valid clock time.') from None
        if matched['recurring']:
            repeat = matched['recurring'].lower().split()[-1]
            values.update(kind='daily' if repeat in ('day','daily') else 'weekly')
            if values['kind'] == 'weekly':
                values['weekday'] = WEEKDAYS.index(repeat)
        else:
            day = local_day + timedelta(days=1) if (matched['relative'] or '').lower() == 'tomorrow' else local_day
            values.update(kind='once', date=matched['day'] or day.isoformat())
    try:
        schedule=Schedule.model_validate(values)
        due=future_due(schedule,now)
        # A relative delay targeting the second repeated wall time cannot be represented
        # by this first-fold schedule. Require explicit review instead of scheduling early.
        if matched['amount'] and due < target.timestamp():
            raise HTTPException(422, 'That delay crosses a repeated clock time. Choose an explicit date and time.')
        title=' '.join(prompt.split())[:120]
        return TaskCreate(title=title,prompt=prompt,model=req.model,project_id=req.project_id,
                          schedule=schedule).model_dump(exclude_none=True) | {'project_id':workspace_store.key(req.project_id)}
    except ValueError:
        raise HTTPException(422, 'Choose a valid, future local date and time.') from None


# Join by immutable key, not by a second stored link. A crash after Runs.enqueue
# commits but before dispatch acknowledgement still exposes exactly that run.
OCCURRENCES = """SELECT o.*, a.id AS analysis_run_id, a.state AS analysis_state,
    a.error AS analysis_error, a.conversation_id, a.updated AS analysis_updated
    FROM scheduled_task_occurrences o LEFT JOIN analysis_runs a ON a.request_key=o.request_key
        AND a.project_id=json_extract(o.request_json,'$.project_id')"""


def occurrence_public(row):
    status = row['analysis_state'] or row['status']
    if status == 'enqueued':
        status = 'unavailable'  # The linked run was deleted; never silently replay it.
    return {
        'id':row['id'], 'analysis_run_id':row['analysis_run_id'],
        'conversation_id':row['conversation_id'], 'due_at':row['due_at'], 'status':status,
        'error': row['analysis_error'] if row['analysis_run_id'] else row['error'],
        'attempts':row['attempts'], 'next_attempt_at':row['next_attempt_at'] if status in PENDING else None,
        'skipped_count':row['skipped_count'], 'created_at':row['created_at'],
        'updated_at':max(row['updated_at'],row['analysis_updated'] or 0),
    }


class Tasks:
    def __init__(self,gateway,runs,submit_factory):
        self.b=gateway
        self.runs=runs
        self.submit_factory=submit_factory
        self.lock=asyncio.Lock()

    def row(self,c,identifier,project_id,include_deleted=False):
        row=c.execute('SELECT * FROM scheduled_tasks WHERE id=? AND project_id=?'+
                      ('' if include_deleted else ' AND deleted=0'),
                      (identifier,workspace_store.key(project_id))).fetchone()
        if row is None:
            raise HTTPException(404,'Task not found in this project')
        return row

    def last(self,c,identifier):
        return c.execute(OCCURRENCES+' WHERE o.task_id=? ORDER BY o.due_at DESC,o.id DESC LIMIT 1',(identifier,)).fetchone()

    def public(self,c,row):
        item={k:row[k] for k in ('id','project_id','title','prompt','model','next_run_at','created_at','updated_at')}
        last=self.last(c,row['id'])
        item.update(schedule=json.loads(row['schedule_json']),enabled=bool(row['enabled']),
                    last_run=occurrence_public(last) if last else None)
        return item

    def list(self,project_id):
        with closing(self.b['db']()) as c:
            workspace_store.project(c,project_id)
            return {'tasks':[self.public(c,row) for row in c.execute(
                'SELECT * FROM scheduled_tasks WHERE project_id=? AND deleted=0 ORDER BY created_at DESC,id',
                (workspace_store.key(project_id),))]}

    def create(self,req,now=None):
        now=time.time() if now is None else now
        due=future_due(req.schedule,now)
        identifier=str(uuid4())
        with closing(self.b['db']()) as c,c:
            project=workspace_store.project(c,req.project_id)
            c.execute("""INSERT INTO scheduled_tasks
                (id,project_id,title,prompt,model,schedule_json,enabled,next_run_at,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (identifier,project['id'],req.title,req.prompt,req.model,
                 req.schedule.model_dump_json(exclude_none=True),int(req.enabled),due if req.enabled else None,now,now))
            return self.public(c,self.row(c,identifier,project['id']))

    @staticmethod
    def cancel_undispatched(c,identifier,now,reason):
        # Reconciliation by request_key protects occurrences that already entered
        # the analysis queue but were not acknowledged before process shutdown.
        c.execute("""UPDATE scheduled_task_occurrences SET status='cancelled',
            error=?,next_attempt_at=NULL,updated_at=?
            WHERE task_id=? AND status IN ('pending','waiting_provider','retrying','failed')
              AND NOT EXISTS(SELECT 1 FROM analysis_runs a WHERE a.request_key=scheduled_task_occurrences.request_key
                    AND a.project_id=json_extract(scheduled_task_occurrences.request_json,'$.project_id'))""",
            (reason,now,identifier))

    def patch(self,identifier,project_id,req,now=None):
        now=time.time() if now is None else now
        with closing(self.b['db']()) as c,c:
            current=self.row(c,identifier,project_id)
            schedule=Schedule.model_validate_json(current['schedule_json'])
            changed=req.schedule is not None and req.schedule!=schedule
            instructions_changed=(req.prompt is not None and req.prompt!=current['prompt']) or (req.model is not None and req.model!=current['model'])
            if changed:
                schedule=req.schedule
            enabled=bool(current['enabled']) if req.enabled is None else req.enabled
            due=current['next_run_at']
            if changed or (enabled and not current['enabled']):
                if not changed and schedule.kind=='once' and c.execute(
                        'SELECT 1 FROM scheduled_task_occurrences WHERE task_id=? AND due_at=?',
                        (identifier,local_slot(schedule,Date.fromisoformat(schedule.date)))).fetchone():
                    due=None
                else:
                    due=future_due(schedule,now)
            if changed or instructions_changed:
                reason='Task schedule, prompt or model changed before dispatch.'
                if not changed and schedule.kind=='once' and due is None:
                    reason+=' Choose a future date and time to run the updated one-off task.'
                self.cancel_undispatched(c,identifier,now,reason)
            if not enabled:
                due=None
            c.execute("""UPDATE scheduled_tasks SET title=?,prompt=?,model=?,schedule_json=?,
                enabled=?,next_run_at=?,updated_at=? WHERE id=?""",
                (req.title or current['title'],req.prompt or current['prompt'],req.model or current['model'],
                 schedule.model_dump_json(exclude_none=True),int(enabled),due,now,identifier))
            return self.public(c,self.row(c,identifier,project_id))

    def delete(self,identifier,project_id,now=None):
        now=time.time() if now is None else now
        with closing(self.b['db']()) as c,c:
            self.row(c,identifier,project_id)
            self.cancel_undispatched(c,identifier,now,'Task deleted before dispatch.')
            c.execute('UPDATE scheduled_tasks SET enabled=0,deleted=1,next_run_at=NULL,updated_at=? WHERE id=?',(now,identifier))
        return {'id':identifier,'deleted':True}

    def history(self,identifier,project_id):
        with closing(self.b['db']()) as c:
            self.row(c,identifier,project_id,include_deleted=True)
            return {'runs':[occurrence_public(row) for row in c.execute(
                OCCURRENCES+' WHERE o.task_id=? ORDER BY o.due_at DESC,o.id DESC LIMIT 100',(identifier,))]}

    def retry(self,identifier,occurrence_id,project_id,now=None):
        now=time.time() if now is None else now
        with closing(self.b['db']()) as c,c:
            task=self.row(c,identifier,project_id)
            if not task['enabled']:
                raise HTTPException(409,'Enable this task before retrying.')
            row=c.execute(OCCURRENCES+' WHERE o.task_id=? AND o.id=?',(identifier,occurrence_id)).fetchone()
            if not row:
                raise HTTPException(404,'Occurrence not found in this task.')
            if row['analysis_run_id'] or row['status'] not in ('failed','retrying','waiting_provider'):
                raise HTTPException(409,'Only an undispatched failed or waiting occurrence can retry here. Inspect the existing analysis run if one was created.')
            other=c.execute(OCCURRENCES+' WHERE o.task_id=? AND o.id<>?',(identifier,occurrence_id)).fetchall()
            if any((r['analysis_state'] or r['status']) in ACTIVE for r in other):
                raise HTTPException(409,'Wait until the other occurrence settles before retrying.')
            c.execute("""UPDATE scheduled_task_occurrences SET status='retrying',error=NULL,
                next_attempt_at=?,updated_at=? WHERE id=?""",(now,now,occurrence_id))
            return occurrence_public(c.execute(OCCURRENCES+' WHERE o.id=?',(occurrence_id,)).fetchone())

    def materialize(self,now):
        # Move cursor and create immutable occurrence in one SQLite transaction.
        with closing(self.b['db']()) as c,c:
            if not c.in_transaction:
                c.execute('BEGIN IMMEDIATE')
            tasks=c.execute("""SELECT * FROM scheduled_tasks
                WHERE deleted=0 AND enabled=1 AND next_run_at<=?
                ORDER BY next_run_at,id LIMIT 100""",(now,)).fetchall()
            for task in tasks:
                schedule=Schedule.model_validate_json(task['schedule_json'])
                due,skipped,following=coalesce_due(schedule,task['next_run_at'],now)
                # Do not flood the shared inference queue while a previous occurrence
                # is waiting on the provider, inference, or a human's write approval.
                active=c.execute(OCCURRENCES+""" WHERE o.task_id=?
                    AND COALESCE(a.state,o.status) IN
                    ('pending','waiting_provider','retrying','queued','running','awaiting_approval')
                    ORDER BY o.due_at DESC LIMIT 1""",(task['id'],)).fetchone()
                if active:
                    c.execute('UPDATE scheduled_task_occurrences SET skipped_count=skipped_count+?,updated_at=? WHERE id=?',
                              (skipped+1,now,active['id']))
                else:
                    # No explicit files or connector grants are persisted here. V2's
                    # ordinary project policy and approval checks run at dispatch.
                    chat={'content':task['prompt'],'model':task['model'],'project_id':task['project_id'],
                          'execution_engine':'v2','generation_mode':'auto','tool_mode':'auto','context_mode':'summary'}
                    c.execute("""INSERT OR IGNORE INTO scheduled_task_occurrences
                        (id,task_id,due_at,request_key,request_json,status,next_attempt_at,skipped_count,created_at,updated_at)
                        VALUES (?,?,?,?,?,'pending',?,?,?,?)""",
                        (str(uuid4()),task['id'],due,f"scheduled:{task['id']}:{int(due)}",
                         json.dumps(chat,sort_keys=True),now,skipped,now,now))
                c.execute('UPDATE scheduled_tasks SET next_run_at=?,updated_at=? WHERE id=?',(following,now,task['id']))

    async def dispatch_one(self,now):
        with closing(self.b['db']()) as c,c:
            if not c.in_transaction:
                c.execute('BEGIN IMMEDIATE')
            # Repair any interrupted acknowledgement without another provider call.
            c.execute("""UPDATE scheduled_task_occurrences SET status='enqueued',
                error=NULL,next_attempt_at=NULL,updated_at=? WHERE status IN
                ('pending','waiting_provider','retrying') AND EXISTS
                (SELECT 1 FROM analysis_runs a WHERE a.request_key=scheduled_task_occurrences.request_key
                    AND a.project_id=json_extract(scheduled_task_occurrences.request_json,'$.project_id'))""",(now,))
            row=c.execute("""SELECT o.* FROM scheduled_task_occurrences o
                JOIN scheduled_tasks t ON t.id=o.task_id
                WHERE t.enabled=1 AND t.deleted=0 AND o.status IN
                ('pending','waiting_provider','retrying') AND o.next_attempt_at<=?
                ORDER BY o.next_attempt_at,o.due_at,o.id LIMIT 1""",(now,)).fetchone()
            if row is None:
                return False
            attempts=row['attempts']+1
            # Persist a retry lease *before* awaiting the existing queue.
            # Stable request_key also deduplicates overlapping process restarts.
            retry_at=now+min(900,60*2**min(4,attempts-1))
            c.execute('UPDATE scheduled_task_occurrences SET attempts=?,next_attempt_at=?,updated_at=? WHERE id=?',
                      (attempts,retry_at,now,row['id']))
        try:
            request=self.submit_factory(request_key=row['request_key'],chat=json.loads(row['request_json']))
            await self.runs.enqueue(request)
            status,error,next_attempt='enqueued',None,None
        except HTTPException as exc:
            if exc.status_code==503:
                status,error,next_attempt='waiting_provider','Inference provider unavailable. Will retry automatically.',retry_at
            elif exc.status_code in (408,429,500,502,504):
                status,error,next_attempt='retrying','Temporary queue or provider failure. Will retry automatically.',retry_at
            elif exc.status_code==400:
                status,error,next_attempt='failed','Model unavailable or task settings rejected. Check the installed model and retry.',None
            elif exc.status_code==409:
                status,error,next_attempt='failed','Queue configuration or task settings conflict. Check Engine V2 availability and retry.',None
            else:
                status,error,next_attempt='failed','Task could not enter the analysis queue. Check project access and task settings.',None
        except asyncio.CancelledError:
            raise
        except Exception:
            status,error,next_attempt='retrying','Temporary queue failure. Will retry automatically.',retry_at
        with closing(self.b['db']()) as c,c:
            # Do not overwrite a newer attempt or resurrect a paused/deleted task.
            c.execute("""UPDATE scheduled_task_occurrences SET status=?,error=?,next_attempt_at=?,updated_at=?
                         WHERE id=? AND attempts=? AND status IN ('pending','waiting_provider','retrying')""",
                      (status,error,next_attempt,max(now,time.time()),row['id'],attempts))
        return True

    async def tick(self,now=None):
        now=time.time() if now is None else now
        async with self.lock:
            self.materialize(now)
            await self.dispatch_one(now)

    async def worker(self):
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning('Scheduled task tick failed (%s). Will retry.',type(exc).__name__)
            await asyncio.sleep(2)


def install(app,gateway):
    from analysis_runs import Submit
    manager=Tasks(gateway,app.state.analysis_runs,Submit)
    app.state.scheduled_tasks=manager
    previous=app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            manager.lock=asyncio.Lock()
            with closing(gateway['db']()) as c,c:
                schema(c)
            worker=asyncio.create_task(manager.worker())
            try:
                yield
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

    app.router.lifespan_context=lifespan
    protected=[Depends(gateway['auth'])]

    @app.get('/api/tasks',dependencies=protected)
    async def listing(project_id:str|None=None):
        return manager.list(project_id)

    @app.post('/api/tasks/draft',dependencies=protected)
    async def draft(req:DraftRequest):
        with closing(gateway['db']()) as c:
            workspace_store.project(c,req.project_id)
        return {'draft':draft_task(req)}

    @app.post('/api/tasks',dependencies=protected,status_code=201)
    async def create(req:TaskCreate):
        async with manager.lock:
            return manager.create(req)

    @app.patch('/api/tasks/{identifier}',dependencies=protected)
    async def patch(identifier:str,req:TaskPatch,project_id:str|None=None):
        async with manager.lock:
            return manager.patch(identifier,project_id,req)

    @app.delete('/api/tasks/{identifier}',dependencies=protected)
    async def delete(identifier:str,project_id:str|None=None):
        async with manager.lock:
            return manager.delete(identifier,project_id)

    @app.get('/api/tasks/{identifier}/runs',dependencies=protected)
    async def history(identifier:str,project_id:str|None=None):
        return manager.history(identifier,project_id)

    @app.post('/api/tasks/{identifier}/runs/{occurrence_id}/retry',dependencies=protected)
    async def retry(identifier:str,occurrence_id:str,project_id:str|None=None):
        async with manager.lock:
            return manager.retry(identifier,occurrence_id,project_id)
