"""Native asynchronous Ollama adapter. No hosted tracing or model substitution."""
import json
import httpx
import model_policy


async def stream_turn(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None):
    payload={'model':req.model,'messages':messages,'stream':True,'think':req.think if think is None else think,
             'keep_alive':model_policy.keep_alive('5m'),'options':{'num_ctx':req.context,'num_predict':output_tokens or req.output_tokens}}
    if tools:payload['tools']=tools
    if format_schema is not None:payload['format']=format_schema
    text=[];calls=[];complete=False;data={}
    async with httpx.AsyncClient(timeout=httpx.Timeout(600,connect=8),trust_env=False) as client:
        async with client.stream('POST',ollama+'/api/chat',json=payload) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line:continue
                data=json.loads(line)
                if not isinstance(data,dict) or data.get('error'):raise ValueError('Ollama returned an error')
                message=data.get('message') or {};delta=message.get('content','')
                if not isinstance(delta,str) or not isinstance(message.get('tool_calls',[]),list):raise ValueError('Invalid model output')
                if delta:text.append(delta);yield {'type':'delta','content':delta}
                calls.extend(message.get('tool_calls') or [])
                if data.get('done'):complete=True;break
    if not complete:raise ValueError('Stream ended without completion')
    if not text and not calls:raise ValueError('No visible output returned')
    yield {'type':'model_result','text':''.join(text),'tool_calls':calls,
           'metrics':{k:data.get(k,0) or 0 for k in ('eval_count','eval_duration','load_duration','prompt_eval_count')},
           'done_reason':data.get('done_reason')}


async def complete_json(ollama,req,messages,schema,output_tokens):
    """Small memory maintenance calls use the selected model and inherited context."""
    result=None
    async for item in stream_turn(ollama,req,messages,format_schema=schema,output_tokens=output_tokens,think=False):
        if item['type']=='model_result':result=item
    if result is None or result['tool_calls']:raise ValueError('Memory maintenance returned an invalid result')
    data=json.loads(result['text'])
    if not isinstance(data,dict):raise ValueError('Structured output must be a JSON object')
    return data,result['metrics']
