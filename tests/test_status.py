from fastapi.testclient import TestClient
import httpx
import app


def test_build_identity_requires_login_and_reports_running_release(monkeypatch):
    monkeypatch.setattr(app, 'PASSWORD', 'test-password-long-enough')
    monkeypatch.setattr(app, 'REVISION', '1234567890abcdef')
    with TestClient(app.app) as client:
        assert client.get('/api/status').status_code == 401
        response = client.get('/api/status', auth=(app.USERNAME, app.PASSWORD))
        assert response.status_code == 200
        assert response.json() == {'app': 'CREW AI', 'version': '0.7.0', 'revision': '1234567890abcdef'}
        assert response.headers['cache-control'] == 'no-store'


def test_ollama_disconnect_reports_unavailable_without_blocking_saved_history(monkeypatch, tmp_path):
    monkeypatch.setattr(app, 'PASSWORD', 'test-password-long-enough')
    monkeypatch.setattr(app, 'DB', tmp_path / 'test.db')
    real_client = httpx.AsyncClient

    def offline(request):
        raise httpx.ConnectError('Simulated tunnel outage', request=request)

    monkeypatch.setattr(app.httpx, 'AsyncClient', lambda **kwargs: real_client(transport=httpx.MockTransport(offline)))
    with TestClient(app.app) as client:
        auth = (app.USERNAME, app.PASSWORD)
        response = client.get('/api/models', auth=auth)
        assert response.status_code == 503
        assert 'unreachable' in response.json()['detail']
        assert client.get('/api/conversations', auth=auth).json() == []
        assert client.get('/api/status', auth=auth).status_code == 200
