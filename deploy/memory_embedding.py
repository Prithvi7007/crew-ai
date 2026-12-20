"""Offline, bounded CPU embedding service for CREW AI's private memory recall.

Only the operator's prepare command uses the network. The serving process loads
one verified local model, binds to IPv4 loopback, and keeps no request history.
"""
import argparse
import ctypes
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import TCPServer
from urllib.request import urlopen

HOST = '127.0.0.1'
PORT = 18181
MODEL = 'crew-minilm-l6-v2-5f1b8cd-v1'
UPSTREAM_MODEL = 'sentence-transformers/all-MiniLM-L6-v2'
UPSTREAM_REPO = 'Qdrant/all-MiniLM-L6-v2-onnx'
REVISION = '5f1b8cd78bc4fb444dd171e59b18f3a3af89a079'
FASTEMBED_VERSION = '0.7.3'
DIMENSIONS = 384
MAX_TEXT_BYTES = 3200
MAX_INPUTS = 49
MAX_REQUEST_BYTES = 1024 * 1024
BATCH_SIZE = 8
# Immutable upstream revision, exact sizes and SHA-256 digests. The ONNX hash
# also matches Hugging Face's published LFS SHA-256 at this revision.
MODEL_FILES = {
    'config.json': (650, '1b4d8e2a3988377ed8b519a31d8d31025a25f1c5f8606998e8014111438efcd7'),
    'model.onnx': (90387630, 'bbd7b466f6d58e646fdc2bd5fd67b2f5e93c0b687011bd4548c420f7bd46f0c5'),
    'special_tokens_map.json': (695, '5d5b662e421ea9fac075174bb0688ee0d9431699900b90662acd44b2a350503a'),
    'tokenizer.json': (711661, 'da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0'),
    'tokenizer_config.json': (1433, 'bd2e06a5b20fd1b13ca988bedc8763d332d242381b4fbc98f8fead4524158f79'),
    'vocab.txt': (231508, '07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3'),
}


def check_file(path, size, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError(f'Missing or invalid model file: {path.name}')
    with path.open('rb') as source:
        actual = hashlib.file_digest(source, 'sha256').hexdigest()
    if actual != digest:
        raise ValueError(f'Model file checksum mismatch: {path.name}')


def verify_model_dir(model_dir):
    model_dir = Path(model_dir)
    for name, (size, digest) in MODEL_FILES.items():
        check_file(model_dir / name, size, digest)


def prepare_model(model_dir):
    """Fetch model weights without sending prompts. Refuse to overwrite files."""
    model_dir = Path(model_dir).absolute()
    if model_dir.exists() or model_dir.is_symlink():
        verify_model_dir(model_dir)
        return
    model_dir.parent.mkdir(parents=True, exist_ok=True)
    url = f'https://huggingface.co/{UPSTREAM_REPO}/resolve/{REVISION}'
    with tempfile.TemporaryDirectory(prefix='.crew-embed-', dir=model_dir.parent) as staging:
        staged_dir = Path(staging) / 'model'
        staged_dir.mkdir(mode=0o755)
        staged_dir.chmod(0o755)
        for name, (size, digest) in MODEL_FILES.items():
            target = staged_dir / name
            # Bound transfer size even if the remote server sends excess data.
            with urlopen(f'{url}/{name}', timeout=120) as response, target.open('xb') as out:
                remaining = size + 1
                while remaining:
                    chunk = response.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        break
                    out.write(chunk)
                    remaining -= len(chunk)
            check_file(target, size, digest)
            target.chmod(0o644)
        if model_dir.exists() or model_dir.is_symlink():
            raise ValueError('Model destination appeared during preparation; refusing to overwrite it')
        staged_dir.rename(model_dir)


def disable_outgoing_network():
    """Linux: prohibit new sockets before importing the embedding runtime.

    The service has already bound its one loopback listener; accept/read/write
    on its existing and accepted connections remain available. Combined with
    the offline model path this prevents telemetry or remote fallback even
    from native dependencies. The operator-only prepare command is exempt.
    """
    lib = ctypes.CDLL('libseccomp.so.2', use_errno=True)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_rule_add.restype = ctypes.c_int
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_load.restype = ctypes.c_int
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    context = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not context:
        raise OSError('Could not initialize outbound-network restriction')
    try:
        deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO(EPERM)
        for name in (b'socket', b'connect', b'socketcall'):
            syscall = lib.seccomp_syscall_resolve_name(name)
            if syscall >= 0 and lib.seccomp_rule_add(context, deny, syscall, 0) != 0:
                raise OSError('Could not restrict outbound networking')
        if lib.seccomp_load(context) != 0:
            raise OSError('Could not enforce outbound-network restriction')
    finally:
        lib.seccomp_release(context)


def unit_vector(values):
    vector = [float(value) for value in values]
    if len(vector) != DIMENSIONS or not all(math.isfinite(v) for v in vector):
        raise ValueError('Invalid embedding result')
    norm = math.sqrt(sum(v * v for v in vector))
    if not math.isfinite(norm) or norm == 0:
        raise ValueError('Invalid embedding norm')
    return [value / norm for value in vector]


class Encoder:
    def __init__(self, model_dir, threads):
        verify_model_dir(model_dir)
        os.environ.update({
            'HF_HUB_OFFLINE': '1',
            'HF_HUB_DISABLE_TELEMETRY': '1',
            'TRANSFORMERS_OFFLINE': '1',
            'TOKENIZERS_PARALLELISM': 'false',
            'OMP_NUM_THREADS': str(threads),
            'OPENBLAS_NUM_THREADS': str(threads),
            'MKL_NUM_THREADS': str(threads),
        })
        from importlib.metadata import version
        if version('fastembed') != FASTEMBED_VERSION:
            raise ValueError('Unverified FastEmbed version; install requirements-embedding.txt')
        import onnxruntime
        onnxruntime.disable_telemetry_events()
        from loguru import logger
        logger.disable('fastembed')
        from fastembed import TextEmbedding
        # A specific verified local path bypasses FastEmbed's downloader entirely.
        # The private temporary cache exists only for the lifespan of this process.
        self.model = TextEmbedding(
            model_name=UPSTREAM_MODEL,
            specific_model_path=str(Path(model_dir).absolute()),
            cache_dir=tempfile.gettempdir(),
            local_files_only=True,
            threads=threads,
            providers=['CPUExecutionProvider'],
        )
        # Do not advertise readiness for bad weights, dimensions or a broken
        # runtime. These fixed, synthetic phrases test semantic ordering.
        similar = self.embed(['How should I stop my computer overheating?',
                              'Avoid excessive heat by cleaning laptop cooling fans.',
                              'My child loves sketching landscapes.'])
        match = sum(a * b for a, b in zip(similar[0], similar[1]))
        unrelated = sum(a * b for a, b in zip(similar[0], similar[2]))
        if match < 0.45 or match - unrelated < 0.2:
            raise ValueError('Model failed the semantic readiness check')

    def embed(self, documents):
        vectors = [unit_vector(vector) for vector in self.model.embed(
            documents, batch_size=BATCH_SIZE, parallel=None)]
        if len(vectors) != len(documents):
            raise ValueError('Invalid embedding result count')
        return vectors


def health():
    return {'status': 'ready', 'model': MODEL, 'upstream': UPSTREAM_MODEL,
            'revision': REVISION, 'runtime': f'fastembed/{FASTEMBED_VERSION}',
            'dimensions': DIMENSIONS, 'device': 'cpu', 'max_inputs': MAX_INPUTS,
            'max_text_bytes': MAX_TEXT_BYTES}


def parse_input(payload):
    if not isinstance(payload, dict) or payload.get('model') != MODEL:
        raise ValueError('Unsupported embedding model')
    documents = payload.get('input')
    if isinstance(documents, str):
        documents = [documents]
    if not isinstance(documents, list) or not 1 <= len(documents) <= MAX_INPUTS:
        raise ValueError('Invalid number of embedding inputs')
    if any(not isinstance(text, str) or len(text.encode('utf-8')) > MAX_TEXT_BYTES
           for text in documents):
        raise ValueError('Invalid embedding input size or type')
    return documents


class EmbeddingServer(HTTPServer):
    # One process and one request at a time: concurrent profiles cannot cause
    # multiple model copies or unbounded parallel batches.
    request_queue_size = 8

    def __init__(self, port, encoder):
        self.encoder = encoder
        super().__init__((HOST, port), EmbeddingHandler)

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name = HOST
        self.server_port = self.server_address[1]

    def handle_error(self, request, client_address):
        # In particular, do not log malformed request lines or request content.
        pass


class EmbeddingHandler(BaseHTTPRequestHandler):
    server_version = 'CREW-memory-embedding'
    sys_version = ''

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {'error': 'Invalid HTTP request'})

    def reply(self, code, payload):
        body = json.dumps(payload, allow_nan=False, separators=(',', ':')).encode('utf-8')
        self.close_connection = True
        try:
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass

    def private_request(self):
        # Reject alternate hosts (including DNS-rebinding attempts) and browser
        # Origin requests. This service is solely for private gateway calls.
        port = self.server.server_address[1]
        return (self.headers.get('Host') in {f'{HOST}:{port}', f'localhost:{port}'}
                and 'Origin' not in self.headers)

    def do_GET(self):
        if not self.private_request():
            self.reply(403, {'error': 'Private loopback service'})
        elif self.path == '/health':
            self.reply(200, health())
        else:
            self.reply(404, {'error': 'Not found'})

    def do_POST(self):
        if not self.private_request():
            self.reply(403, {'error': 'Private loopback service'})
            return
        if self.path != '/api/embed':
            self.reply(404, {'error': 'Not found'})
            return
        if (self.headers.get_content_type() != 'application/json'
                or 'Transfer-Encoding' in self.headers
                or len(self.headers.get_all('Content-Length', [])) != 1):
            self.reply(400, {'error': 'Expected bounded JSON body'})
            return
        try:
            length = int(self.headers['Content-Length'])
            if not 0 < length <= MAX_REQUEST_BYTES:
                self.reply(413, {'error': 'Embedding request too large'})
                return
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError('Incomplete request')
            documents = parse_input(json.loads(body))
        except (ValueError, TypeError, UnicodeError, socket.timeout, RecursionError):
            self.reply(400, {'error': 'Invalid embedding request'})
            return
        try:
            vectors = self.server.encoder.embed(documents)
            self.reply(200, {'model': MODEL, 'embeddings': vectors})
        except Exception:
            # No text, model tracebacks or details from a request reach logs.
            self.reply(503, {'error': 'Embedding inference unavailable'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir', required=True, type=Path)
    parser.add_argument('--port', type=int, default=PORT)
    parser.add_argument('--threads', type=int, choices=(1, 2), default=2)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare', action='store_true', help='Operator-only pinned model download')
    mode.add_argument('--check', action='store_true', help='Offline model readiness check, then exit')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Invalid port')
    try:
        if args.prepare:
            prepare_model(args.model_dir)
            print('Verified pinned embedding model files.', flush=True)
            return
        if args.check:
            disable_outgoing_network()
            Encoder(args.model_dir, args.threads)
            print(json.dumps(health()), flush=True)
            return
        with EmbeddingServer(args.port, None) as server:
            disable_outgoing_network()
            server.encoder = Encoder(args.model_dir, args.threads)
            print(f'Embedding ready: {MODEL}; {HOST}:{args.port}', flush=True)
            server.serve_forever()
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(2, f'Embedding startup failed: {type(exc).__name__}. Check pinned model files, dependencies, and port.\n')


if __name__ == '__main__':
    main()
