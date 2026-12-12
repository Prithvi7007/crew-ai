"""Shared bounded artifact policy for gateway and runner (no user code execution)."""
import os

MIB=1024*1024
DEFAULT_BYTES=4*MIB
MAX_BYTES=8*MIB


def artifact_limit():
    value=int(os.getenv('CREW_PYTHON_ARTIFACT_BYTES',str(DEFAULT_BYTES)))
    if not MIB<=value<=MAX_BYTES:
        raise ValueError('CREW_PYTHON_ARTIFACT_BYTES must be between 1 and 8 MiB')
    return value
