"""Gateway client for the restricted local runner; no local execution fallback."""
import base64
import hashlib
import os
import httpx

SOCKET = os.getenv('CREW_PYTHON_SOCKET', '')
TOOL = {'type': 'function', 'function': {'name': 'run_python',
        'description': 'Run Python offline. Selected files are in /work/input under the provided names. '
                       'Use pandas/numpy/matplotlib. Save downloadable results in /work/output (create it first). '
                       'Print numerical results. Network and package installation are unavailable.',
        'parameters': {'type': 'object', 'properties': {'code': {'type': 'string'}}, 'required': ['code']}}}


async def policy():
    if not SOCKET:
        return {'ready': False}
    try:
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=SOCKET),
                                     timeout=6, trust_env=False) as client:
            r = await client.get('http://runner/health')
            if r.status_code == 200 and isinstance(r.json(), dict):
                return r.json()
    except (httpx.HTTPError, ValueError):
        pass
    return {'ready': False}


async def ready():
    return (await policy()).get('ready') is True


async def run(code, files):
    if not SOCKET:
        raise ValueError('Python runner is not configured.')
    payload = {'code': code, 'files': [{'name': f['name'], 'data': base64.b64encode(f['data']).decode()} for f in files]}
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=SOCKET),
                                 timeout=httpx.Timeout(180, connect=5), trust_env=False) as client:
        r = await client.post('http://runner/run', json=payload)
        r.raise_for_status()
        data = r.json()
        # Treat returned output as data; only normalized fields reach UI/persistence.
        if not isinstance(data.get('stdout'), str) or not isinstance(data.get('stderr'), str) or not isinstance(data.get('artifacts'), list):
            raise ValueError('Invalid Python result')
        artifacts = []
        for item in data['artifacts']:
            raw = base64.b64decode(item['data'], validate=True)
            if len(raw) != item['size'] or len(raw) > 1024 * 1024:
                raise ValueError('Invalid Python artifact')
            artifacts.append({'name': str(item['name'])[:200], 'size': len(raw), 'data': item['data'], 'sha256':hashlib.sha256(raw).hexdigest()})
        return {'code': code, 'stdout': data['stdout'][:65536], 'stderr': data['stderr'][:65536],
                'exit_code': data.get('exit_code'), 'timed_out': bool(data.get('timed_out')),
                'truncated': bool(data.get('truncated')), 'artifacts': artifacts}
