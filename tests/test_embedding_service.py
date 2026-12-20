"""HTTP and model-identity contracts; no dependency downloads in unit tests."""
import json
import subprocess
import sys
import threading
from pathlib import Path
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError

import pytest

from deploy import memory_embedding as embedding

ROOT = Path(__file__).resolve().parents[1]


class FakeEncoder:
    def embed(self, documents):
        return [[1.0] + [0.0] * (embedding.DIMENSIONS - 1) for _ in documents]


@pytest.fixture
def endpoint():
    with embedding.EmbeddingServer(0, FakeEncoder()) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join(timeout=5)


def request(endpoint, path, payload=None, headers=None):
    body = None if payload is None else json.dumps(payload).encode()
    req = Request(endpoint + path, data=body, headers={'Content-Type': 'application/json', **(headers or {})})
    opener = build_opener(ProxyHandler({}))
    try:
        response = opener.open(req, timeout=3)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.load(response)


def test_loopback_contract_and_no_text_echo(endpoint, capsys):
    status, result = request(endpoint, '/health')
    assert status == 200
    assert result['model'] == embedding.MODEL
    assert result['dimensions'] == 384
    assert result['revision'] == embedding.REVISION
    secret = 'private-embedding-request'
    status, result = request(endpoint, '/api/embed', {'model': embedding.MODEL, 'input': [secret, 'other profile']})
    assert status == 200
    assert len(result['embeddings']) == 2
    assert len(result['embeddings'][0]) == 384
    assert secret not in json.dumps(result)
    assert secret not in str(capsys.readouterr())


@pytest.mark.parametrize('payload', [
    {'model': 'other', 'input': ['hi']},
    {'model': embedding.MODEL, 'input': []},
    {'model': embedding.MODEL, 'input': [2]},
    {'model': embedding.MODEL, 'input': ['é' * 1601]},
    {'model': embedding.MODEL, 'input': ['x'] * 50},
])
def test_reject_invalid_input(endpoint, payload):
    status, result = request(endpoint, '/api/embed', payload)
    assert status == 400
    assert 'embeddings' not in result


def test_reject_foreign_host_and_browser_requests(endpoint):
    valid = {'model': embedding.MODEL, 'input': ['hello']}
    assert request(endpoint, '/api/embed', valid, {'Host': 'other.test'})[0] == 403
    assert request(endpoint, '/api/embed', valid, {'Origin': 'https://other.test'})[0] == 403


def test_invalid_model_artifact_detected(tmp_path):
    artifact = tmp_path / 'model.onnx'
    artifact.write_bytes(b'not the pinned model')
    with pytest.raises(ValueError):
        embedding.verify_model_dir(tmp_path)


def test_outbound_network_prohibited_by_kernel():
    if not sys.platform.startswith('linux'):
        pytest.skip('Linux-only production restriction')
    check = """
import socket
from deploy.memory_embedding import disable_outgoing_network
disable_outgoing_network()
try:
    socket.socket()
except PermissionError:
    print('denied')
else:
    raise AssertionError('New sockets must be denied')
"""
    result = subprocess.run([sys.executable, '-c', check], cwd=ROOT, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'denied'


def test_vector_shape_and_normalization():
    out = embedding.unit_vector([3.0, 4.0] + [0.0] * 382)
    assert out[:2] == [.6, .8]
    with pytest.raises(ValueError):
        embedding.unit_vector([0.0] * 384)
    with pytest.raises(ValueError):
        embedding.unit_vector([float('nan')] * 384)
