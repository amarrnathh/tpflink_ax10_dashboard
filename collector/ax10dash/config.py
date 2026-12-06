import os
import secrets
from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    pass


def _int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f'{name} must be an integer') from exc
    if value < minimum:
        raise ConfigError(f'{name} must be >= {minimum}')
    return value


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, '').strip().lower()
    if not raw:
        return default
    return raw in ('1', 'true', 'yes', 'on')


def _secret_key(data_dir: Path) -> str:
    """Use SECRET_KEY if set, otherwise persist a generated one so sessions survive restarts."""
    env_key = os.environ.get('SECRET_KEY', '').strip()
    if env_key:
        if len(env_key) < 32:
            raise ConfigError('SECRET_KEY must be at least 32 characters')
        return env_key
    key_file = data_dir / 'secret_key'
    if key_file.exists():
        return key_file.read_text().strip()
    key = secrets.token_urlsafe(48)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(key)
    return key


@dataclass(frozen=True)
class Config:
    router_host: str
    router_username: str
    router_password: str
    router_client: str
    router_timeout: int
    poll_interval: int
    relogin_backoff: int
    auth_fail_backoff: int
    data_dir: Path
    ui_port: int
    metrics_port: int
    dashboard_username: str
    dashboard_password: str
    secret_key: str
    session_hours: int
    cookie_secure: bool
    offline_export_days: int
    retention_days: int
    timezone: str

    @classmethod
    def from_env(cls) -> 'Config':
        router_password = os.environ.get('ROUTER_PASSWORD', '')
        if not router_password:
            raise ConfigError('ROUTER_PASSWORD is required')

        dashboard_username = os.environ.get('DASHBOARD_USERNAME', '').strip()
        dashboard_password = os.environ.get('DASHBOARD_PASSWORD', '')
        if not dashboard_username:
            raise ConfigError('DASHBOARD_USERNAME is required')
        if len(dashboard_password) < 12:
            raise ConfigError('DASHBOARD_PASSWORD is required and must be at least 12 characters')
        if dashboard_password == router_password:
            raise ConfigError('DASHBOARD_PASSWORD must differ from ROUTER_PASSWORD')

        router_client = os.environ.get('ROUTER_CLIENT', 'sg').strip().lower()
        if router_client not in ('sg', 'auto'):
            raise ConfigError('ROUTER_CLIENT must be "sg" or "auto"')

        data_dir = Path(os.environ.get('DATA_DIR', '/data'))
        data_dir.mkdir(parents=True, exist_ok=True)
        retention_days = _int('RETENTION_DAYS', 60)

        return cls(
            router_host=os.environ.get('ROUTER_HOST', 'http://192.168.0.1').rstrip('/'),
            router_username=os.environ.get('ROUTER_USERNAME', 'admin'),
            router_password=router_password,
            router_client=router_client,
            router_timeout=_int('ROUTER_TIMEOUT', 15),
            poll_interval=_int('POLL_INTERVAL', 15, minimum=5),
            relogin_backoff=_int('RELOGIN_BACKOFF', 300, minimum=0),
            auth_fail_backoff=_int('AUTH_FAIL_BACKOFF', 900, minimum=60),
            data_dir=data_dir,
            ui_port=_int('UI_INTERNAL_PORT', 8080),
            metrics_port=_int('METRICS_PORT', 9120),
            dashboard_username=dashboard_username,
            dashboard_password=dashboard_password,
            secret_key=_secret_key(data_dir),
            session_hours=_int('SESSION_HOURS', 12),
            cookie_secure=_bool('COOKIE_SECURE', False),
            offline_export_days=min(_int('OFFLINE_EXPORT_DAYS', 30), retention_days),
            retention_days=retention_days,
            timezone=os.environ.get('TZ', 'UTC') or 'UTC',
        )
