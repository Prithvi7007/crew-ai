"""Separate narrow Unix-socket service. Never grant the chat gateway Docker access."""
import asyncio
from artifact_policy import artifact_limit
import base64
import json
import os
import re
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request

IMAGE = os.getenv('CREW_PYTHON_IMAGE', 'crew-ai-python:0.5.0')
TIMEOUT = int(os.getenv('CREW_PYTHON_SECONDS', 60))
MAX_INPUT = int(os.getenv('CREW_PYTHON_INPUT_BYTES', 32 * 1024 * 1024))
MAX_ARTIFACT = artifact_limit()
# Base64, bounded stdout/stderr JSON escaping, metadata.
MAX_RESPONSE = ((MAX_ARTIFACT + 2) // 3) * 4 + 1024 * 1024
slot = asyncio.Lock()
cleanup_failed = False


@asynccontextmanager
async def lifespan(application):
    await reconcile()
    try:
        yield
    finally:
        await reconcile()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def validate(payload):
    if not isinstance(payload, dict) or set(payload) != {'code', 'files'}:
        raise ValueError('Expected code and files')
    if not isinstance(payload['code'], str) or not payload['code'].strip() or len(payload['code'].encode()) > 200000:
        raise ValueError('Invalid code size')
    if not isinstance(payload['files'], list):
        raise ValueError('Invalid files')
    used, names = len(payload['code'].encode()), set()
    for item in payload['files']:
        if not isinstance(item, dict) or set(item) != {'name', 'data'} or not isinstance(item['name'], str):
            raise ValueError('Invalid input file')
        name = item['name']
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}', name) or name in ('.', '..') or name in names:
            raise ValueError('Invalid input filename')
        names.add(name)
        try:
            used += len(base64.b64decode(item['data'], validate=True))
        except (ValueError, TypeError):
            raise ValueError('Invalid input encoding') from None
        if used > MAX_INPUT:
            raise ValueError('Python inputs exceed server resources')


def docker_command(name):
    return ['docker', 'create', '--name', name, '--label', 'crew.ai.sandbox=true', '--pull', 'never', '--network', 'none',
            '--read-only', '--user', '65532:65532', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', '--pids-limit', '64',
            '--memory', '512m', '--memory-swap', '512m', '--cpus', '1',
            '--ulimit', 'nofile=256:256', '--log-driver', 'none', '--init',
            '--tmpfs', '/work:rw,nosuid,nodev,size=67108864,mode=1777',
            '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=16777216,mode=1777',
            '--env', 'CREW_ARTIFACT_MAX_BYTES='+str(MAX_ARTIFACT),
            '-i', IMAGE]


async def command(args, timeout, capture=False):
    p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
                                             stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
        return p.returncode, out, err
    except BaseException:
        if p.returncode is None:
            p.kill()
            await p.wait()
        raise


async def remove(name):
    global cleanup_failed
    try:
        code, _, err = await command(['docker', 'rm', '-f', name], 10)
        if code and b'No such container: ' + name.encode() not in err:
            raise ValueError('Container removal failed; runner requires operator recovery')
    except BaseException:
        cleanup_failed = True
        raise


async def reconcile():
    global cleanup_failed
    cleanup_failed = True
    code, out, _ = await command(['docker', 'ps', '-aq', '--filter', 'label=crew.ai.sandbox=true'], 10, capture=True)
    if code:
        raise ValueError('Cannot reconcile Python containers')
    for identifier in out.decode().split():
        if not re.fullmatch('[a-f0-9]{12,64}', identifier):
            raise ValueError('Invalid container identity from daemon')
        await remove(identifier)
    cleanup_failed = False


async def execute(payload):
    if cleanup_failed:
        raise ValueError('Runner quarantined after a container cleanup failure')
    validate(payload)
    name = 'crew-python-' + uuid4().hex
    process = None
    try:
        async def create():
            code, _, _ = await command(docker_command(name), 15)
            if code:
                raise ValueError('Python container could not be created')
        # Establish ownership before starting code. On cancellation, finish the
        # bounded create before removal, so an in-flight daemon create cannot
        # race a no-such-container cleanup and subsequently start orphaned code.
        creation = asyncio.create_task(create())
        try:
            await asyncio.shield(creation)
        except asyncio.CancelledError:
            await creation
            raise
        process = await asyncio.create_subprocess_exec('docker', 'start', '-ai', name,
                  stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        async def read(pipe):
            data = bytearray()
            while part := await pipe.read(65536):
                data.extend(part)
                if len(data) > MAX_RESPONSE:
                    raise ValueError('Python output exceeded server resources')
            return bytes(data)
        async def communicate():
            async def write():
                try:
                    process.stdin.write(json.dumps(payload).encode())
                    await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    process.stdin.close()
            _, out, err, _ = await asyncio.gather(write(), read(process.stdout), read(process.stderr), process.wait())
            if process.returncode:
                raise ValueError('Python container could not finish; check runner resources and image.')
            data = json.loads(out)
            if not isinstance(data, dict) or not {'stdout', 'stderr', 'exit_code', 'timed_out', 'artifacts', 'truncated'} <= data.keys():
                raise ValueError('Invalid Python result')
            return data
        return await asyncio.wait_for(communicate(), TIMEOUT)
    except asyncio.TimeoutError:
        return {'stdout': '', 'stderr': 'Python exceeded its execution time.', 'exit_code': None,
                'timed_out': True, 'artifacts': [], 'truncated': False}
    finally:
        # Shield cleanup from caller disconnect; completion waits for container removal.
        cleanup = asyncio.create_task(remove(name))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()


@app.get('/health')
async def health():
    try:
        code, _, _ = await command(['docker', 'image', 'inspect', IMAGE], 5)
        ready = code == 0 and not cleanup_failed
    except (OSError, asyncio.TimeoutError):
        ready = False
    return {'ready': ready, 'seconds': TIMEOUT, 'network': False, 'memory_bytes': 512 * 1024 * 1024,
            'cpus': 1, 'processes': 64, 'work_bytes': 64 * 1024 * 1024,
            'stdout_bytes': 65536, 'stderr_bytes': 65536, 'artifact_bytes': MAX_ARTIFACT,
            'input_bytes': MAX_INPUT}


@app.post('/run')
async def run(request: Request):
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > MAX_INPUT * 2 + 200000:
            raise HTTPException(413, 'Python input too large')
    try:
        payload = json.loads(raw)
        validate(payload)
    except (ValueError, TypeError):
        raise HTTPException(422, 'Invalid Python input') from None
    if slot.locked():
        raise HTTPException(409, 'Python runner is busy')
    async with slot:
        task = asyncio.create_task(execute(payload))
        try:
            while not task.done():
                if await request.is_disconnected():
                    task.cancel()
                    raise HTTPException(499, 'Caller disconnected')
                await asyncio.wait({task}, timeout=0.2)
            return task.result()
        except (OSError, ValueError):
            raise HTTPException(503, 'Python runner unavailable or returned an invalid result') from None
        finally:
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, OSError, ValueError):
                pass
