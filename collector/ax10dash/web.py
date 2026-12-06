import hashlib
import hmac
import secrets
import threading
import time
from datetime import timedelta

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for

from .router import local_transfer_likely, normalize_mac
from .store import LinkError

MAX_FAILURES = 5
FAILURE_WINDOW = 900


class LoginLimiter:
    """Per-client-IP lockout after repeated failed logins."""

    def __init__(self, max_failures: int = MAX_FAILURES, window: int = FAILURE_WINDOW):
        self._max = max_failures
        self._window = window
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        items = [t for t in self._failures.get(key, []) if now - t < self._window]
        if items:
            self._failures[key] = items
        else:
            self._failures.pop(key, None)
        return items

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._recent(key, time.time())) >= self._max

    def fail(self, key: str) -> None:
        with self._lock:
            now = time.time()
            self._failures[key] = self._recent(key, now) + [now]

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def create_app(cfg, poller, store) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.secret_key,
        SESSION_COOKIE_NAME='ax10dash_session',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_SECURE=cfg.cookie_secure,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=cfg.session_hours),
        MAX_CONTENT_LENGTH=16 * 1024,
    )
    limiter = LoginLimiter()
    expected_user = _digest(cfg.dashboard_username)
    expected_pass = _digest(cfg.dashboard_password)
    # Changing DASHBOARD_PASSWORD invalidates every existing session.
    credential_version = hmac.new(cfg.secret_key.encode(), expected_pass, hashlib.sha256).hexdigest()[:16]

    def logged_in() -> bool:
        return session.get('user') is not None and session.get('cv') == credential_version

    def check_csrf() -> None:
        token = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token', '')
        if not token or not hmac.compare_digest(token, session.get('csrf', '')):
            abort(403)

    @app.before_request
    def require_login():
        if request.endpoint in ('login', 'healthz', 'static') or logged_in():
            return None
        if request.path.startswith('/api/'):
            return jsonify(error='authentication required'), 401
        return redirect(url_for('login'))

    @app.after_request
    def security_headers(response):
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'")
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        if request.endpoint != 'static':
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/healthz')
    def healthz():
        return jsonify(ok=True)

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if logged_in():
            return redirect(url_for('index'))
        client_ip = request.remote_addr or 'unknown'
        error = None
        status = 200
        if request.method == 'POST':
            token = request.form.get('csrf_token', '')
            if not token or not hmac.compare_digest(token, session.get('login_csrf', '')):
                reason = 'no session cookie sent' if not request.cookies.get(app.config['SESSION_COOKIE_NAME']) \
                    else 'form token does not match'
                app.logger.warning('Rejected dashboard login from %s: %s', client_ip, reason)
                error, status = 'Your login form expired. Please try again.', 400
            elif limiter.blocked(client_ip):
                error, status = 'Too many failed attempts. Try again in 15 minutes.', 429
            else:
                user_ok = hmac.compare_digest(_digest(request.form.get('username', '')), expected_user)
                pass_ok = hmac.compare_digest(_digest(request.form.get('password', '')), expected_pass)
                if user_ok and pass_ok:
                    limiter.reset(client_ip)
                    session.clear()
                    session.permanent = True
                    session['user'] = cfg.dashboard_username
                    session['cv'] = credential_version
                    session['csrf'] = secrets.token_urlsafe(32)
                    app.logger.info('Dashboard login for %s from %s', cfg.dashboard_username, client_ip)
                    return redirect(url_for('index'))
                limiter.fail(client_ip)
                app.logger.warning('Failed dashboard login from %s', client_ip)
                error, status = 'Invalid username or password.', 401
        # Reuse the token so a second load of /login (another tab, browser preloading) does not
        # invalidate a form that is already open.
        if not session.get('login_csrf'):
            session['login_csrf'] = secrets.token_urlsafe(32)
        return render_template('login.html', error=error, csrf_token=session['login_csrf']), status

    @app.post('/logout')
    def logout():
        check_csrf()
        session.clear()
        return redirect(url_for('login'))

    @app.get('/')
    def index():
        return render_template('index.html', csrf_token=session['csrf'], user=session['user'])

    @app.get('/api/overview')
    def overview():
        now = time.time()
        snapshot = poller.latest
        live = {c.mac: c for c in snapshot.clients} if snapshot else {}
        devices = []
        for row in store.devices(now):
            # A device may have several MACs online at once (e.g. one per SSID); combine their live values.
            members = [live[m['mac']] for m in row['macs'] if m['mac'] in live]
            row['live'] = bool(members)
            if members:
                def best(attr):
                    values = [getattr(c, attr) for c in members if getattr(c, attr) is not None]
                    return max(values) if values else None
                row.update(down_bps=sum(c.down_bytes_per_sec or 0 for c in members),
                           up_bps=sum(c.up_bytes_per_sec or 0 for c in members),
                           signal_dbm=best('signal_dbm'), tx_rate_kbps=best('tx_rate_kbps'),
                           rx_rate_kbps=best('rx_rate_kbps'), online_seconds=best('online_seconds'),
                           wifi_pps=sum((c.rx_pps or 0) + (c.tx_pps or 0) for c in members)
                           if any(c.rx_pps is not None or c.tx_pps is not None for c in members) else None,
                           local_transfer=any(local_transfer_likely(c) for c in members))
            devices.append(row)
        router = None
        if snapshot:
            r = snapshot.router
            router = {
                'model': r.model, 'hardware': r.hardware, 'firmware': r.firmware, 'conn_type': r.conn_type,
                'wan_ip': r.wan_ip, 'wan_gateway': r.wan_gateway, 'wan_dns': r.wan_dns, 'lan_ip': r.lan_ip,
                'wan_uptime_seconds': r.wan_uptime_seconds, 'internet_status': r.internet_status,
                'cpu': r.cpu, 'mem_usage': r.mem_usage, 'wifi': r.wifi, 'taken_at': snapshot.taken_at,
            }
        return jsonify(now=now, collector=poller.state(), router=router, devices=devices,
                       retention_days=store.retention_days)

    @app.get('/api/devices/<mac>')
    def device(mac):
        mac = normalize_mac(mac)
        row = store.device(mac)
        if row is None:
            return jsonify(error='not found'), 404
        now = time.time()
        return jsonify(device=row, hourly=store.hourly(mac, now), daily=store.daily(mac, now),
                       sessions=store.sessions(mac))

    @app.post('/api/devices/<mac>/link')
    def link_device(mac):
        check_csrf()
        target = normalize_mac(str((request.get_json(silent=True) or {}).get('target', '')))
        try:
            device = store.link(normalize_mac(mac), target)
        except LinkError as exc:
            return jsonify(error=str(exc)), 400
        app.logger.info('Linked %s into device %s', normalize_mac(mac), device)
        return jsonify(device=device)

    @app.post('/api/devices/<mac>/unlink')
    def unlink_device(mac):
        check_csrf()
        if not store.unlink(normalize_mac(mac)):
            return jsonify(error='not linked'), 400
        return jsonify(ok=True)

    @app.get('/api/usage')
    def usage():
        mac = request.args.get('mac', '').strip()
        if mac:
            mac = normalize_mac(mac)
            if store.device(mac) is None:
                return jsonify(error='not found'), 404
        try:
            hours = max(1, min(int(request.args.get('hours', 24)), 168))
        except ValueError:
            hours = 24
        points = store.hourly(mac or None, time.time(), hours)
        totals = {k: sum(p[k] for p in points) for k in ('bytes', 'down', 'up')}
        return jsonify(mac=mac or None, hours=hours, points=points, totals=totals)

    @app.post('/api/pause')
    def pause():
        check_csrf()
        payload = request.get_json(silent=True) or {}
        try:
            minutes = int(payload.get('minutes', 15))
        except (TypeError, ValueError):
            minutes = 15
        poller.pause(max(1, min(minutes, 240)))
        return jsonify(poller.state())

    @app.post('/api/resume')
    def resume():
        check_csrf()
        poller.resume()
        return jsonify(poller.state())

    return app
