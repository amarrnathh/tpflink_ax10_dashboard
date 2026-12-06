import re

import pytest

from ax10dash.config import Config
from ax10dash.store import Store
from ax10dash.web import create_app


class FakePoller:
    latest = None
    paused_until = 0.0
    paused_for = None

    def state(self):
        return {'paused': False}

    def pause(self, minutes):
        self.paused_for = minutes

    def resume(self):
        pass


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('ROUTER_PASSWORD', 'router-pass')
    monkeypatch.setenv('DASHBOARD_USERNAME', 'admin')
    monkeypatch.setenv('DASHBOARD_PASSWORD', 'correct horse battery')
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    cfg = Config.from_env()
    store = Store(tmp_path / 'db.sqlite3')
    poller = FakePoller()
    flask_app = create_app(cfg, poller, store)
    flask_app.poller = poller
    yield flask_app
    store.close()


def login(client, password='correct horse battery'):
    page = client.get('/login').get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    return client.post('/login', data={'username': 'admin', 'password': password, 'csrf_token': token})


def test_everything_except_login_requires_auth(app):
    client = app.test_client()
    assert client.get('/').status_code == 302
    assert client.get('/api/overview').status_code == 401
    assert client.get('/api/devices/AA:BB:CC:DD:EE:01').status_code == 401
    assert client.get('/api/usage').status_code == 401
    assert client.get('/healthz').status_code == 200


def test_login_then_api_access_and_csrf_on_writes(app):
    client = app.test_client()
    assert login(client).status_code == 302
    assert client.get('/api/overview').status_code == 200
    assert client.post('/api/pause', json={'minutes': 5}).status_code == 403
    html = client.get('/').get_data(as_text=True)
    token = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
    assert client.post('/api/pause', json={'minutes': 5}, headers={'X-CSRF-Token': token}).status_code == 200
    assert app.poller.paused_for == 5


def test_lockout_after_repeated_failures(app):
    client = app.test_client()
    for _ in range(5):
        assert login(client, 'wrong-password').status_code == 401
    assert login(client).status_code == 429


def test_short_dashboard_password_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv('ROUTER_PASSWORD', 'router-pass')
    monkeypatch.setenv('DASHBOARD_USERNAME', 'admin')
    monkeypatch.setenv('DASHBOARD_PASSWORD', 'short')
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    with pytest.raises(Exception, match='at least 12'):
        Config.from_env()


def test_login_form_survives_a_second_page_load(app):
    client = app.test_client()
    first = client.get('/login').get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', first).group(1)
    client.get('/login')
    response = client.post('/login', data={'username': 'admin', 'password': 'correct horse battery',
                                           'csrf_token': token})
    assert response.status_code == 302
