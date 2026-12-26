"""Native asynchronous Ollama adapter with bounded, observable inference."""
import asyncio
from contextlib import suppress
import json
import logging
import os
import time

import httpx
import model_policy
import betelgeuse_backend

LOG=logging.getLogger(__name__)


def limits():
    # No HTTP read cutoff. The application watchdog measures meaningful
    # model events, not TCP keepalives or blank lines.
    idle=int(os.getenv('CREW_MODEL_IDLE_SECONDS','1200'))
    total=int(os.getenv('CREW_MODEL_TOTAL_SECONDS','3600'))
    if not 30<=idle<=7200 or not idle<=total<=14400:
        raise ValueError('Invalid model watchdog configuration')
    return idle,total


class ModelFailure(httpx.HTTPError):
    def __init__(self,kind,stage,elapsed,*,status=None,recoverable=True):
        self.kind=kind
        self.stage=stage
        self.elapsed=round(elapsed,1)
        self.status=status
        self.recoverable=recoverable
        detail=f'{kind} during {stage} after {self.elapsed}s'
        if status is not None:detail+=f' (HTTP {status})'
        super().__init__(detail+'.')


async def _provider_lines(response):
    async for event in betelgeuse_backend.events(response):
        yield json.dumps(event, ensure_ascii=False)


async def stream_turn(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None,on_progress=None):
    payload={'model':req.model,'messages':messages,'stream':True,'think':req.think if think is None else think,
             'keep_alive':model_policy.keep_alive('5m'),'options':{'num_ctx':req.context,'num_predict':output_tokens or req.output_tokens}}
    if tools:payload['tools']=tools
    if format_schema is not None:payload['format']=format_schema
    use_betelgeuse=betelgeuse_backend.enabled()
    idle,total=limits()
    started=time.monotonic()
    stage='connecting';last=started;chunks=0;visible_chars=0;thinking_chars=0;tool_events=0
    text=[];calls=[];complete=False;data={}
    def notify(state):
        if on_progress:
            on_progress({'state':state,'elapsed_s':round(time.monotonic()-started),
                         'silent_s':round(time.monotonic()-last),'chunks':chunks,
                         'visible_chars':visible_chars,'thinking_chars':thinking_chars,
                         'tool_events':tool_events,'idle_limit_s':idle})
    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            notify(stage)
    monitor=asyncio.create_task(heartbeat()) if on_progress else None
    try:
        # Retry only a connect failure before an HTTP connection was established.
        # Never replay a request after headers or any model output. Tool execution
        # happens outside this adapter and remains protected by the durable ledger.
        for attempt in range(2):
            stage='connecting'
            notify(stage)
            try:
                async with asyncio.timeout(max(0,total-(time.monotonic()-started))):
                    async with asyncio.timeout(idle) as watchdog:
                        async with httpx.AsyncClient(timeout=httpx.Timeout(None,connect=8,write=30,pool=8),trust_env=False) as client:
                            endpoint=ollama+'/api/chat'
                            if use_betelgeuse:
                                payload=await betelgeuse_backend.payload(client,req,messages,tools=tools,
                                    output_tokens=output_tokens,format_schema=format_schema,think=think)
                                endpoint=betelgeuse_backend.url()+'/v1/chat/completions'
                            async with client.stream('POST',endpoint,json=payload) as response:
                                stage='response headers';response.raise_for_status()
                                stage='awaiting model output'
                                async for line in (_provider_lines(response) if use_betelgeuse else response.aiter_lines()):
                                    if not line:continue
                                    try:data=json.loads(line)
                                    except ValueError:raise ModelFailure('InvalidJSON',stage,time.monotonic()-started,recoverable=False) from None
                                    if not isinstance(data,dict):raise ModelFailure('InvalidModelEvent',stage,time.monotonic()-started,recoverable=False)
                                    if data.get('error'):raise ModelFailure('BetelgeuseStreamError' if use_betelgeuse else 'OllamaStreamError',stage,time.monotonic()-started,recoverable=False)
                                    message=data.get('message') or {}
                                    if not isinstance(message,dict):raise ModelFailure('InvalidModelMessage',stage,time.monotonic()-started,recoverable=False)
                                    delta=message.get('content','');thinking=message.get('thinking','');new_calls=message.get('tool_calls') or []
                                    if not isinstance(delta,str) or not isinstance(thinking,str) or not isinstance(new_calls,list):
                                        raise ModelFailure('InvalidModelOutput',stage,time.monotonic()-started,recoverable=False)
                                    if delta or thinking or new_calls or data.get('tool_activity') or data.get('done'):
                                        last=time.monotonic();watchdog.reschedule(asyncio.get_running_loop().time()+idle)
                                        chunks+=1;visible_chars+=len(delta);thinking_chars+=len(thinking);tool_events+=len(new_calls)+int(bool(data.get('tool_activity')))
                                        if delta or new_calls:stage='receiving model output'
                                        elif thinking:stage='model reasoning'
                                        if chunks==1:notify(stage)
                                    if delta:text.append(delta);yield {'type':'delta','content':delta}
                                    calls.extend(new_calls)
                                    if data.get('done'):complete=True;break
                break
            except (httpx.ConnectError,httpx.ConnectTimeout) as error:
                if stage=='connecting' and attempt==0:
                    notify('retrying connection')
                    await asyncio.sleep(2)
                    continue
                raise ModelFailure(type(error).__name__,stage,time.monotonic()-started) from None
            except TimeoutError:
                kind='TotalDeadlineExceeded' if time.monotonic()-started>=total-.1 else 'ModelInactivityTimeout'
                raise ModelFailure(kind,stage,time.monotonic()-started) from None
            except httpx.HTTPStatusError as error:
                code=error.response.status_code
                raise ModelFailure(type(error).__name__,stage,time.monotonic()-started,status=code,recoverable=code>=500 or code==429) from None
            except ModelFailure:
                raise
            except (ValueError,KeyError,TypeError,AttributeError) as error:
                if not use_betelgeuse:raise
                raise ModelFailure('InvalidBetelgeuseResponse',stage,time.monotonic()-started,recoverable=False) from None
            except httpx.HTTPError as error:
                raise ModelFailure(type(error).__name__,stage,time.monotonic()-started) from None
        if not complete:raise ModelFailure('IncompleteModelStream',stage,time.monotonic()-started)
        if not text and not calls:
            kind=('StructuredOutputBudgetExhausted' if format_schema is not None and data.get('done_reason') in ('length','max_tokens') else 'NoVisibleOutput')
            raise ModelFailure(kind,stage,time.monotonic()-started,recoverable=False)
    except ModelFailure as error:
        LOG.warning('Model inference failure: %s; chunks=%d visible_chars=%d reasoning_chars=%d tool_events=%d',error,chunks,visible_chars,thinking_chars,tool_events)
        raise
    finally:
        if monitor:
            monitor.cancel()
            with suppress(asyncio.CancelledError):await monitor
    yield {'type':'model_result','text':''.join(text),'tool_calls':calls,
           'metrics':{k:data.get(k,0) or 0 for k in ('eval_count','eval_duration','load_duration','prompt_eval_count')},
           'model_trace':{'model_id_validated':bool(use_betelgeuse),
               'thinking':req.think if think is None else think,
               'generated_tokens':data.get('eval_count') if type(data.get('eval_count')) is int else None,
               'prompt_tokens':data.get('prompt_eval_count') if type(data.get('prompt_eval_count')) is int else None,
               'elapsed_s':round(time.monotonic()-started,3)},
           'done_reason':data.get('done_reason')}


async def complete_json(ollama,req,messages,schema,output_tokens,*,think=False):
    """Small memory maintenance calls use the selected model and inherited context."""
    started=time.monotonic()
    result=None
    async for item in stream_turn(ollama,req,messages,format_schema=schema,output_tokens=output_tokens,think=think):
        if item['type']=='model_result':result=item
    if result is None or result['tool_calls']:raise ValueError('Memory maintenance returned an invalid result')
    try:data=json.loads(result['text'])
    except json.JSONDecodeError:
        if result.get('done_reason') in ('length','max_tokens'):
            raise ModelFailure('StructuredOutputBudgetExhausted','receiving model output',time.monotonic()-started,recoverable=False) from None
        raise
    if not isinstance(data,dict):raise ValueError('Structured output must be a JSON object')
    return data,result['metrics']


async def planning_json(ollama,req,messages,schema,output_tokens,*,think=False,max_output_tokens=None,on_failure=None):
    """Recover inference-only calls without replaying validated planning work.

    No external tool can execute here. A transient failure gets one replay at
    the same budget; verified token exhaustion can advance the internal budget
    within the caller's remaining context. Never switch model or thinking mode.
    A persistent or non-recoverable failure propagates with its real cause.
    """
    budget=output_tokens
    ceiling=max(budget,max_output_tokens or budget)
    replayed=set()
    while True:
        try:
            return await complete_json(ollama,req,messages,schema,budget,think=think)
        except ModelFailure as error:
            next_budget=budget
            if error.kind=='StructuredOutputBudgetExhausted':
                next_budget=min(ceiling,max(budget+1,budget*2))
                retry=next_budget>budget
            elif error.recoverable or error.kind=='NoVisibleOutput':
                retry=budget not in replayed
                replayed.add(budget)
            else:
                retry=False
            if on_failure:
                on_failure(error,budget,next_budget if retry else None)
            if not retry:raise
            budget=next_budget
