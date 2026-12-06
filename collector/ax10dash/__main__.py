import logging
import signal
import sys

from prometheus_client import start_http_server
from prometheus_client.core import CollectorRegistry
from waitress import serve

from .config import Config, ConfigError
from .metrics import RouterCollector
from .poller import Poller
from .store import Store
from .web import create_app


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    # The router library may log full router responses (which include Wi-Fi passphrases) on errors.
    logging.getLogger('tplinkrouterc6u').setLevel(logging.CRITICAL)
    log = logging.getLogger('ax10dash')

    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        log.error('Configuration error: %s', exc)
        return 2

    store = Store(cfg.data_dir / 'ax10dash.sqlite3', timezone=cfg.timezone,
                  session_gap=max(120, cfg.poll_interval * 4), retention_days=cfg.retention_days)
    poller = Poller(cfg, store)

    registry = CollectorRegistry()
    registry.register(RouterCollector(cfg, poller, store))
    start_http_server(cfg.metrics_port, registry=registry)

    def shutdown(signum, _frame):
        log.info('Received signal %s, logging out of router', signum)
        poller.stop()
        store.mark_all_offline()
        store.close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    poller.start()
    log.info('UI on :%d, metrics on :%d, polling %s every %ds', cfg.ui_port, cfg.metrics_port,
             cfg.router_host, cfg.poll_interval)
    serve(create_app(cfg, poller, store), host='0.0.0.0', port=cfg.ui_port, threads=4, ident='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
