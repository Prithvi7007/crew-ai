"""Service-owned MCP bearer credentials, separate from chat and release data.

Only the manager may write records; every read verifies owner, mode and shape.
Records bind a credential to an exact operator catalog and random connection epoch.
"""
import json
import os
import re
import stat
import tempfile
from pathlib import Path

_ID=re.compile(r'[a-z][a-z0-9_-]{0,31}')
_HEX=re.compile(r'[0-9a-f]{64}')
_MAX=8192
MAX_DIRECT_CONNECTORS=16


class ConnectionError(ValueError):
    pass


def valid_token(token):
    return isinstance(token,str) and 0<len(token)<=4096 and all(33<=ord(c)<=126 for c in token)


def directory(create=False):
    db=Path(os.getenv('CREW_AI_DB',str(Path(__file__).resolve().parent/'data/chat.db')))
    d=db.parent/'mcp-connections'
    if create:d.mkdir(mode=0o700,exist_ok=True)
    try:s=d.lstat()
    except FileNotFoundError:return None
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=os.geteuid() or s.st_mode&0o077:
        raise ConnectionError('MCP credential directory is unsafe')
    return d


def filename(identifier):
    if not isinstance(identifier,str) or not _ID.fullmatch(identifier):
        raise ConnectionError('Invalid MCP connection identifier')
    return identifier+'.json'


def validate(record):
    if (not isinstance(record,dict) or set(record)!={'token','catalog_digest','epoch'}
            or not valid_token(record['token'])
            or any(not isinstance(record[k],str) or not _HEX.fullmatch(record[k]) for k in ('catalog_digest','epoch'))):
        raise ConnectionError('Invalid MCP credential record')


def load(identifier):
    name=filename(identifier)
    try:
        d=directory()
        if d is None:return None
        try:fd=os.open(d/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:return None
        with os.fdopen(fd,'rb') as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_mode&0o077:
                raise ConnectionError('MCP credential file is unsafe')
            raw=f.read(_MAX+1)
        if len(raw)>_MAX:raise ConnectionError('Invalid MCP credential record')
        record=json.loads(raw);validate(record);return record
    except (OSError,ValueError,TypeError,UnicodeError,RecursionError):
        raise ConnectionError('MCP credential record unavailable or unsafe') from None


def save(identifier,record):
    name=filename(identifier);validate(record)
    raw=json.dumps(record,separators=(',',':')).encode()
    if len(raw)>_MAX:raise ConnectionError('Invalid MCP credential record')
    try:
        d=directory(create=True)
        fd,tmp=tempfile.mkstemp(prefix='.connection-',dir=d)
        try:
            with os.fdopen(fd,'wb') as f:
                os.fchmod(f.fileno(),0o600);f.write(raw);f.flush();os.fsync(f.fileno())
            os.replace(tmp,d/name)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
    except (OSError,ValueError):
        raise ConnectionError('Could not save MCP credential safely') from None


def remove(identifier):
    name=filename(identifier)
    try:
        d=directory()
        if d is None:return
        # Unlink only the exact record, never follow a symlink.
        (d/name).unlink(missing_ok=True)
    except (OSError,ValueError):
        raise ConnectionError('Could not remove MCP credential safely') from None
