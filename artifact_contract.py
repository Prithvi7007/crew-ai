"""Bounded output verification for explicit document-generation requests."""
import asyncio
from artifact_policy import artifact_limit
import base64
import binascii
import hashlib
from pathlib import Path
import re
import sys

FORMATS = {
    'png': re.compile(r'\bpng\b', re.I),
    'pdf': re.compile(r'\bpdf\b', re.I),
    'docx': re.compile(r'\b(?:docx|word document)\b', re.I),
    'xlsx': re.compile(r'\b(?:xlsx|excel|spreadsheet)\b', re.I),
    'pptx': re.compile(r'\b(?:pptx|powerpoint)\b', re.I),
}
MAX_BYTES = artifact_limit()
MAX_REPAIRS = 2


def formats(text):
    return [name for name, pattern in FORMATS.items() if pattern.search(text)]


async def validate_bytes(kind, raw):
    """Parse in a separate bounded fixed-code process, never execute document content."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, '-I', str(Path(__file__).with_name('artifact_worker.py')), kind, str(MAX_BYTES),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.communicate(raw), timeout=12)
        return proc.returncode == 0
    except asyncio.TimeoutError:
        return False
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def validate_provider_bytes(kind,raw,token):
    # Pass the private literal through stdin only. The bounded archive worker
    # checks compressed data and decoded archive members or PNG data.
    import struct
    if not isinstance(token,str):return False
    secret=token.encode()
    if not 1<=len(secret)<=4096 or kind not in ('pptx','png') or not 0<len(raw)<=MAX_BYTES:return False
    proc=await asyncio.create_subprocess_exec(
        sys.executable,'-I',str(Path(__file__).with_name('artifact_worker.py')),kind,str(MAX_BYTES),'--deny-reflection',
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.communicate(struct.pack('>I',len(secret))+secret+raw),timeout=12)
        return proc.returncode==0
    except asyncio.TimeoutError:return False
    finally:
        if proc.returncode is None:proc.kill();await proc.wait()


async def inspect_result(result, expected):
    """Validate only requested document types. Return a copy plus trusted verification metadata."""
    result = {**result, 'artifacts': [dict(a) for a in result.get('artifacts', [])]}
    accepted, rejected = [], []
    for item in result['artifacts']:
        name = item.get('name', '')
        kind = Path(name).suffix.lower().lstrip('.') if isinstance(name, str) else ''
        if kind not in expected:
            continue
        valid = False
        try:
            if (result.get('exit_code') == 0 and not result.get('timed_out')
                and isinstance(name, str) and 0 < len(name) <= 200
                and not any(c in name for c in ('/', '\\', '\x00', '\r', '\n'))
                and type(item.get('size')) is int and 0 < item['size'] <= MAX_BYTES
                and isinstance(item.get('data'), str)
                and len(item['data']) <= ((MAX_BYTES + 2) // 3) * 4):
                raw = base64.b64decode(item['data'], validate=True)
                if len(raw) == item['size'] and hashlib.sha256(raw).hexdigest() == item.get('sha256'):
                    valid = await validate_bytes(kind, raw)
        except (ValueError, TypeError, OSError, binascii.Error):
            valid = False
        item['verified_document'] = valid
        if valid:
            accepted.append(kind)
        else:
            rejected.append(name)
    # Do not make known-invalid requested documents available for download.
    result['artifacts'] = [a for a in result['artifacts'] if a.get('verified_document') is not False]
    result['document_validation'] = {'accepted': sorted(set(accepted)), 'rejected': rejected}
    return result


def missing(expected, evidence):
    verified = {k for r in evidence.get('python', [])
                for k in r.get('document_validation', {}).get('accepted', [])}
    return [k for k in expected if k not in verified]


def final_text(expected, evidence):
    absent = missing(expected, evidence)
    present = [k.upper() for k in expected if k not in absent]
    parts = []
    if present:
        parts.append('Created and structurally verified: ' + ', '.join(present) + '. Use the download buttons in the Python results.')
    if absent:
        parts.append('I could not generate a verified ' + ', '.join(k.upper() for k in absent) +
                     (' file' if 'png' in absent else ' document')+' within this run. The tool results show the available error details. No successful file creation is claimed for the missing formats.')
    return '\n\n'.join(parts)
