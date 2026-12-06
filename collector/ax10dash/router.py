"""Read-only access to the router.

Only an explicit whitelist of fields is copied out of router responses. The raw
status payload contains every Wi-Fi passphrase in plain text, so raw responses and
library exception messages (which embed the response) must never be logged.
"""
import logging
from dataclasses import dataclass, field

from tplinkrouterc6u import TplinkRouterProvider, TplinkRouterSG

log = logging.getLogger(__name__)

STATUS_PATH = 'admin/status?form=all&operation=read'
CLIENTS_PATH = 'admin/smart_network?form=game_accelerator&operation=loadDevice'
WIFI_STATS_PATH = 'admin/wireless?form=statistics'
INTERNET_PATH = 'admin/status?form=internet'


def normalize_mac(mac: str) -> str:
    return mac.strip().upper().replace('-', ':')


def _num(value, cast=float):
    if value in (None, ''):
        return None
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def _on(value) -> bool | None:
    if value is None:
        return None
    return str(value).lower() in ('on', 'true', '1')


@dataclass
class Client:
    mac: str
    name: str
    ip: str = ''
    conn: str = 'unknown'
    device_type: str = ''
    guest: bool = False
    traffic_bytes: int | None = None
    down_bytes_per_sec: float | None = None
    up_bytes_per_sec: float | None = None
    tx_rate_kbps: int | None = None
    rx_rate_kbps: int | None = None
    online_seconds: float | None = None
    signal_dbm: int | None = None
    tx_packets: int | None = None
    rx_packets: int | None = None
    tx_pps: float | None = None
    rx_pps: float | None = None


@dataclass
class RouterInfo:
    model: str = ''
    hardware: str = ''
    firmware: str = ''
    conn_type: str = ''
    wan_ip: str = ''
    wan_gateway: str = ''
    wan_dns: list = field(default_factory=list)
    lan_ip: str = ''
    wan_uptime_seconds: int | None = None
    internet_status: str = ''
    cpu: dict = field(default_factory=dict)
    mem_usage: float | None = None
    wifi: dict = field(default_factory=dict)


@dataclass
class Snapshot:
    taken_at: float
    router: RouterInfo
    clients: list


def parse_router(status: dict, internet: dict | None, firmware) -> RouterInfo:
    info = RouterInfo()
    if firmware is not None:
        info.model = firmware.model or ''
        info.hardware = firmware.hardware_version or ''
        info.firmware = firmware.firmware_version or ''
    info.conn_type = str(status.get('wan_ipv4_conntype') or '')
    info.wan_ip = str(status.get('wan_ipv4_ipaddr') or '')
    info.wan_gateway = str(status.get('wan_ipv4_gateway') or '')
    info.wan_dns = [d for d in (status.get('wan_ipv4_pridns'), status.get('wan_ipv4_snddns'))
                    if d and d != '0.0.0.0']
    info.lan_ip = str(status.get('lan_ipv4_ipaddr') or '')
    info.wan_uptime_seconds = _num(status.get('wan_ipv4_uptime'), int)
    for key, label in (('cpu_usage', 'all'), ('cpu1_usage', 'cpu1'), ('cpu2_usage', 'cpu2')):
        value = _num(status.get(key))
        if value is not None:
            info.cpu[label] = value
    info.mem_usage = _num(status.get('mem_usage'))
    if internet:
        info.internet_status = str(internet.get('internet_status') or '')

    for network, prefix in (('main', 'wireless'), ('guest', 'guest'), ('iot', 'iot')):
        for band, suffix in (('2.4G', '2g'), ('5G', '5g')):
            enabled = _on(status.get(f'{prefix}_{suffix}_enable'))
            if enabled is not None:
                info.wifi[f'{network}_{band}'] = enabled
    return info


def parse_clients(status: dict, smart_rows: list | None, wifi_stats: list | None) -> list:
    clients: dict[str, Client] = {}

    lists = (('access_devices_wired', False), ('access_devices_wireless_host', False),
             ('access_devices_wireless_guest', True))
    for key, guest in lists:
        for item in status.get(key) or []:
            mac = item.get('macaddr')
            if not mac:
                continue
            mac = normalize_mac(mac)
            clients[mac] = Client(mac=mac, name=str(item.get('hostname') or ''),
                                  ip=str(item.get('ipaddr') or ''),
                                  conn=str(item.get('wire_type') or 'unknown'), guest=guest)

    for item in smart_rows or []:
        mac = item.get('mac')
        if not mac:
            continue
        mac = normalize_mac(mac)
        online = _num(item.get('onlineTime'))
        client = clients.get(mac)
        if client is None:
            # Rows only in the smart-network list with onlineTime 0 are history, not live clients.
            if not online:
                continue
            client = Client(mac=mac, name=str(item.get('deviceName') or ''),
                            ip=str(item.get('ip') or ''), guest=bool(item.get('isGuest')))
            clients[mac] = client
        if not online and online is not None:
            clients.pop(mac, None)
            continue
        client.name = str(item.get('deviceName') or client.name)
        client.ip = str(item.get('ip') or client.ip)
        client.conn = str(item.get('deviceTag') or client.conn)
        client.device_type = str(item.get('deviceType') or '')
        client.traffic_bytes = _num(item.get('trafficUsage'), int)
        client.down_bytes_per_sec = _num(item.get('downloadSpeed'))
        client.up_bytes_per_sec = _num(item.get('uploadSpeed'))
        client.tx_rate_kbps = _num(item.get('txrate'), int)
        client.rx_rate_kbps = _num(item.get('rxrate'), int)
        client.online_seconds = online
        client.signal_dbm = _num(item.get('signal'), int)

    for item in wifi_stats or []:
        mac = item.get('mac')
        if not mac:
            continue
        client = clients.get(normalize_mac(mac))
        if client is not None:
            client.tx_packets = _num(item.get('txpkts'), int)
            client.rx_packets = _num(item.get('rxpkts'), int)

    return list(clients.values())


# Local (device-to-device) transfers are invisible to trafficUsage but do move the router's
# Wi-Fi packet counters (verified on AX10 v3 fw 1.3.4). Bulk transfers run ~1400 bytes per
# packet, so many packets with almost no internet bytes means a local transfer.
LOCAL_MIN_PPS = 300
LOCAL_MAX_INTERNET_BYTES_PER_PACKET = 100


def annotate_packet_rates(previous: 'Snapshot | None', current: 'Snapshot') -> None:
    if previous is None:
        return
    elapsed = current.taken_at - previous.taken_at
    if elapsed <= 0:
        return
    old = {c.mac: c for c in previous.clients}
    for client in current.clients:
        before = old.get(client.mac)
        if before is None:
            continue
        for counter, rate in (('rx_packets', 'rx_pps'), ('tx_packets', 'tx_pps')):
            a, b = getattr(before, counter), getattr(client, counter)
            if a is not None and b is not None and b >= a:
                setattr(client, rate, (b - a) / elapsed)


def local_transfer_likely(client: Client) -> bool | None:
    if client.rx_pps is None and client.tx_pps is None:
        return None
    pps = (client.rx_pps or 0) + (client.tx_pps or 0)
    internet = (client.down_bytes_per_sec or 0) + (client.up_bytes_per_sec or 0)
    return pps >= LOCAL_MIN_PPS and internet < pps * LOCAL_MAX_INTERNET_BYTES_PER_PACKET


class RouterSession:
    """Owns one logged-in router session. The router allows a single admin session."""

    def __init__(self, cfg):
        self._cfg = cfg
        self._router = None
        self._firmware = None

    @property
    def connected(self) -> bool:
        return self._router is not None

    def connect(self) -> None:
        cfg = self._cfg
        if cfg.router_client == 'auto':
            router = TplinkRouterProvider.get_client(cfg.router_host, cfg.router_password,
                                                     cfg.router_username, timeout=cfg.router_timeout)
        else:
            router = TplinkRouterSG(cfg.router_host, cfg.router_password, cfg.router_username,
                                    timeout=cfg.router_timeout)
        router.authorize()
        self._router = router
        try:
            self._firmware = router.get_firmware()
        except Exception as exc:
            log.warning('Could not read firmware info (%s)', type(exc).__name__)

    def close(self) -> None:
        router, self._router = self._router, None
        if router is None:
            return
        try:
            router.logout()
        except Exception as exc:
            log.debug('Logout failed (%s)', type(exc).__name__)

    def drop(self) -> None:
        """Forget the session without logging out (it is already invalid)."""
        self._router = None

    def _optional(self, path: str, data: str):
        try:
            return self._router.request(path, data)
        except Exception as exc:
            log.debug('Optional request %s failed (%s)', path.split('?')[0], type(exc).__name__)
            return None

    def fetch(self, now: float) -> Snapshot:
        if self._router is None:
            raise RuntimeError('not connected')
        status = self._router.request(STATUS_PATH, 'operation=read')
        smart_rows = self._router.request(CLIENTS_PATH, 'operation=loadDevice')
        wifi_stats = self._optional(WIFI_STATS_PATH, 'operation=load')
        internet = self._optional(INTERNET_PATH, 'operation=read')
        router_info = parse_router(status, internet, self._firmware)
        clients = parse_clients(status, smart_rows, wifi_stats)
        return Snapshot(taken_at=now, router=router_info, clients=clients)
