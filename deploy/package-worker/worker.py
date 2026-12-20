"""Socket-activated worker for the reviewed Google Maps MCP package.

Run ONLY within the dedicated per-profile, immutable systemd jail documented in
docs/mcp-package-worker.md. No remote command line or installation is accepted.
"""
import asyncio
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import sys

PACKAGE = "@cablate/mcp-google-map"
SECRET_NAME = "GOOGLE_MAPS_API_KEY"
INSTALL = Path("/opt/crew-maps")
CLI = INSTALL / "node_modules/@cablate/mcp-google-map/dist/cli.js"
PACKAGE_JSON = CLI.parent.parent / "package.json"
PIN = INSTALL / "pin.json"
NODE = "/usr/bin/node"
REQUEST_LIMIT = 65536
RESPONSE_LIMIT = 262144
SESSION_REQUEST_LIMIT = 1024 * 1024
SESSION_RESPONSE_LIMIT = 4 * 1024 * 1024
ACTIVE_SECONDS = 900
TIMEOUT = 8


def _json(raw):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError()
            out[key] = value
        return out
    def reject(_):
        raise ValueError()
    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject)


def _trusted_file(path, limit):
    for directory in path.parents:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError()
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError()
    return raw


def _credentials(profile, raw):
    if os.geteuid() == 0 or profile not in ("primary", "secondary"):
        raise ValueError()
    pin = _json(_trusted_file(PIN, 16384))
    package_meta = _json(_trusted_file(PACKAGE_JSON, 65536))
    # The immutable image and lockfile digest are reviewed/verified at
    # provisioning. Verify that the root-owned runtime pin and entrypoint
    # package version agree with the originating gateway's exact pin.
    info = CLI.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or not isinstance(pin, dict)
            or set(pin) != {"package", "version", "artifact_sha256"}
            or pin["package"] != PACKAGE or package_meta.get("name") != PACKAGE
            or not isinstance(pin["version"], str)
            or not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})", pin["version"])
            or package_meta.get("version") != pin["version"]
            or not isinstance(pin["artifact_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", pin["artifact_sha256"])):
        raise ValueError()
    request = _json(raw)
    if not isinstance(request, dict) or set(request) != {"protocol", "profile", "package", "version", "artifact_sha256", "credentials"}:
        raise ValueError()
    credentials = request["credentials"]
    if (type(request["protocol"]) is not int or request["protocol"] != 1 or request["profile"] != profile
            or any(request[k] != pin[k] for k in pin)
            or not isinstance(credentials, dict) or set(credentials) != {SECRET_NAME}):
        raise ValueError()
    token = credentials[SECRET_NAME]
    if not isinstance(token, str) or not 1 <= len(token) <= 4096 or not all(33 <= ord(c) <= 126 for c in token):
        raise ValueError()
    return token


async def _forward(reader, writer, line_limit, total_limit):
    consumed = 0
    while True:
        try:
            line = await reader.readuntil(b"\n")
        except asyncio.IncompleteReadError:
            return
        consumed += len(line)
        if len(line) > line_limit or consumed > total_limit:
            raise ValueError()
        writer.write(line)
        await asyncio.wait_for(writer.drain(), TIMEOUT)


async def _stop(process):
    # An MCP server may fork. The systemd unit has KillMode=control-group,
    # while the wrapper also kills its own subprocess group on disconnect.
    if process.stdin is not None:
        process.stdin.close()
    if process.returncode is None:
        try:
            await asyncio.wait_for(process.wait(), 1)
        except TimeoutError:
            pass
    if process.returncode is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(process.wait(), 1)
    except TimeoutError:
        pass


async def run(profile):
    if os.geteuid() == 0:
        return
    # systemd passes a connected AF_UNIX stream as fd 0. No TCP listener.
    connected = socket.socket(fileno=0)
    if connected.family != socket.AF_UNIX:
        connected.close()
        return
    reader, writer = await asyncio.open_connection(sock=connected, limit=REQUEST_LIMIT)
    process = None
    tasks = []
    try:
        async with asyncio.timeout(ACTIVE_SECONDS):
            request = await asyncio.wait_for(reader.readuntil(b"\n"), TIMEOUT)
            if len(request) > 16384:
                return
            token = _credentials(profile, request)
            process = await asyncio.create_subprocess_exec(
                NODE, str(CLI), "--stdio",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env={"PATH": "/usr/bin", "HOME": "/tmp", "TMPDIR": "/tmp",
                     "LANG": "C.UTF-8", SECRET_NAME: token},
                cwd="/tmp", start_new_session=True, limit=RESPONSE_LIMIT,
            )
            # never include a credential, package output or error in ACK
            writer.write(b'{"ready":true}\n')
            await asyncio.wait_for(writer.drain(), TIMEOUT)
            tasks = [
                asyncio.create_task(_forward(reader, process.stdin, REQUEST_LIMIT, SESSION_REQUEST_LIMIT)),
                asyncio.create_task(_forward(process.stdout, writer, RESPONSE_LIMIT, SESSION_RESPONSE_LIMIT)),
            ]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (Exception, asyncio.CancelledError):
        # Provider-controlled output, arguments and secrets are never logged.
        pass
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if process is not None:
            await _stop(process)
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 1)
        except (OSError, TimeoutError):
            pass


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in ("primary", "secondary"):
        try:
            asyncio.run(run(sys.argv[1]))
        except Exception:
            # A socket/setup failure has no diagnostic data safe to publish.
            sys.exit(1)
