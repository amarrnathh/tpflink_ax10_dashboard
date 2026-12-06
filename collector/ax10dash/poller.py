import logging
import threading
import time

from requests.exceptions import RequestException
from tplinkrouterc6u.common.exception import AuthorizeError

from .router import RouterSession, annotate_packet_rates

log = logging.getLogger(__name__)


class Poller:
    """Polls the router on a background thread.

    TP-Link allows one admin session. If someone logs in through the browser the
    collector's session is invalidated; it then waits RELOGIN_BACKOFF before logging
    back in so it does not immediately kick the browser user out. A wrong password
    waits AUTH_FAIL_BACKOFF to stay clear of the router's login lockout.
    """

    def __init__(self, cfg, store, session: RouterSession | None = None):
        self._cfg = cfg
        self._store = store
        self._session = session or RouterSession(cfg)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self.latest = None
        self.last_success = None
        self.last_error = None
        self.last_duration = None
        self.errors_total = 0
        self.next_attempt = 0.0
        self.paused_until = 0.0
        self._network_failures = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name='poller', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=self._cfg.router_timeout + 5)
        with self._lock:
            self._session.close()

    def pause(self, minutes: int) -> None:
        with self._lock:
            self.paused_until = time.time() + minutes * 60
            self._session.close()
            self.latest = None
        log.info('Collection paused for %d minutes; router session released', minutes)
        self._wake.set()

    def resume(self) -> None:
        with self._lock:
            self.paused_until = 0.0
            self.next_attempt = 0.0
        log.info('Collection resumed')
        self._wake.set()

    def state(self) -> dict:
        now = time.time()
        return {
            'paused': self.paused_until > now,
            'paused_until': self.paused_until if self.paused_until > now else None,
            'last_success': self.last_success,
            'last_error': self.last_error,
            'next_attempt': self.next_attempt if self.next_attempt > now else None,
            'poll_interval': self._cfg.poll_interval,
        }

    def _run(self) -> None:
        while not self._stop.is_set():
            now = time.time()
            wait = self._cfg.poll_interval
            if self.paused_until > now:
                wait = min(self.paused_until - now, 30)
            elif self.next_attempt > now:
                wait = min(self.next_attempt - now, 30)
            else:
                self.poll_once()
            self._wake.wait(wait)
            self._wake.clear()

    def poll_once(self) -> None:
        started = time.time()
        with self._lock:
            if self.paused_until > started:
                return
            try:
                if not self._session.connected:
                    self._session.connect()
                    log.info('Logged in to router')
                snapshot = self._session.fetch(started)
                annotate_packet_rates(self.latest, snapshot)
                self._store.record(snapshot.clients, started)
                self.latest = snapshot
                self.last_success = started
                self.last_error = None
                self._network_failures = 0
            except AuthorizeError:
                self._fail('login rejected (check ROUTER_USERNAME / ROUTER_PASSWORD)', self._cfg.auth_fail_backoff)
                self._session.drop()
            except RequestException as exc:
                # Router unreachable; the session may still be valid, so keep it and retry with backoff.
                self._network_failures += 1
                delay = min(self._cfg.poll_interval * 2 ** self._network_failures, 300)
                self._fail(f'router unreachable ({type(exc).__name__})', delay)
            except Exception as exc:
                # Usually the session was taken over by a browser login.
                had_session = self.last_success is not None and self.latest is not None
                self._session.drop()
                self.latest = None
                delay = self._cfg.relogin_backoff if had_session else self._cfg.poll_interval * 4
                self._fail(f'router session lost or request failed ({type(exc).__name__})', delay)
            finally:
                self.last_duration = time.time() - started

    def _fail(self, message: str, delay: float) -> None:
        self.errors_total += 1
        self.last_error = message
        self.next_attempt = time.time() + delay
        log.warning('%s; next attempt in %ds', message, int(delay))
