import time

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, InfoMetricFamily

from .router import local_transfer_likely

# device is the id shared by every MAC linked to one physical device (private MAC rotation).
CLIENT_LABELS = ['mac', 'device', 'name']


class RouterCollector:
    """Builds metrics on scrape from the poller's latest snapshot and the SQLite totals.

    When there is no fresh snapshot (paused, logged out, router unreachable) live
    per-client metrics are omitted rather than reported as stale values.
    """

    def __init__(self, cfg, poller, store):
        self._cfg = cfg
        self._poller = poller
        self._store = store

    def describe(self):
        return []

    def collect(self):
        now = time.time()
        poller = self._poller
        snapshot = poller.latest
        fresh = snapshot is not None and now - snapshot.taken_at < self._cfg.poll_interval * 4

        yield GaugeMetricFamily('tplink_router_up', 'Whether the last router poll succeeded recently',
                                value=1 if fresh else 0)
        yield GaugeMetricFamily('tplink_collector_paused', 'Whether collection is paused from the UI',
                                value=1 if poller.paused_until > now else 0)
        yield CounterMetricFamily('tplink_collector_poll_errors', 'Failed router polls', value=poller.errors_total)
        if poller.last_success:
            yield GaugeMetricFamily('tplink_collector_last_success_timestamp_seconds',
                                    'Unix time of the last successful poll', value=poller.last_success)
        if poller.last_duration is not None:
            yield GaugeMetricFamily('tplink_collector_poll_duration_seconds', 'Duration of the last poll',
                                    value=poller.last_duration)

        devices = self._store.mac_rows(now, since_days=self._cfg.offline_export_days)
        total = CounterMetricFamily('tplink_client_traffic_bytes',
                                    'Internet bytes used by the client (download + upload), from the router '
                                    'trafficUsage counter. Excludes local device-to-device transfers.',
                                    labels=CLIENT_LABELS)
        down = CounterMetricFamily('tplink_client_download_bytes',
                                   'Bytes downloaded by the client (estimated split of the router counter)',
                                   labels=CLIENT_LABELS)
        up = CounterMetricFamily('tplink_client_upload_bytes',
                                 'Bytes uploaded by the client (estimated split of the router counter)',
                                 labels=CLIENT_LABELS)
        last_seen = GaugeMetricFamily('tplink_client_last_seen_timestamp_seconds',
                                      'Unix time the client was last seen online', labels=CLIENT_LABELS)
        for device in devices:
            labels = [device['mac'], device['device'], device['device_name'] or device['device']]
            total.add_metric(labels, device['total_bytes'])
            down.add_metric(labels, device['down_bytes'])
            up.add_metric(labels, device['up_bytes'])
            last_seen.add_metric(labels, device['last_seen'])
        yield from (total, down, up, last_seen)

        if not fresh:
            return

        router = snapshot.router
        yield from self._router_metrics(router)
        yield from self._client_metrics(snapshot.clients, devices)

    def _router_metrics(self, router):
        info = InfoMetricFamily('tplink_router', 'Router identity and WAN details')
        info.add_metric([], {
            'model': router.model, 'hardware': router.hardware, 'firmware': router.firmware,
            'conn_type': router.conn_type, 'wan_ip': router.wan_ip, 'wan_gateway': router.wan_gateway,
            'lan_ip': router.lan_ip, 'dns': ' '.join(router.wan_dns),
        })
        yield info

        cpu = GaugeMetricFamily('tplink_router_cpu_usage_ratio', 'CPU usage (0-1)', labels=['cpu'])
        for name, value in router.cpu.items():
            cpu.add_metric([name], value)
        yield cpu
        if router.mem_usage is not None:
            yield GaugeMetricFamily('tplink_router_memory_usage_ratio', 'Memory usage (0-1)', value=router.mem_usage)
        if router.wan_uptime_seconds is not None:
            yield GaugeMetricFamily('tplink_router_wan_uptime_seconds', 'WAN connection uptime',
                                    value=router.wan_uptime_seconds)
        if router.internet_status:
            yield GaugeMetricFamily('tplink_router_internet_connected', 'Internet status reported by the router',
                                    value=1 if router.internet_status == 'connected' else 0)
        wifi = GaugeMetricFamily('tplink_router_wifi_enabled', 'Wi-Fi network enabled', labels=['network', 'band'])
        for key, enabled in router.wifi.items():
            network, band = key.split('_', 1)
            wifi.add_metric([network, band], 1 if enabled else 0)
        yield wifi

    def _client_metrics(self, clients, devices):
        known = {d['mac']: d for d in devices}
        online_macs = {c.mac for c in clients}

        def client_labels(client):
            row = known.get(client.mac)
            if row is None:
                return [client.mac, client.mac, client.name or client.mac]
            return [client.mac, row['device'], row['device_name'] or row['device']]

        def gauge(name, doc):
            return GaugeMetricFamily(name, doc, labels=CLIENT_LABELS)

        online = gauge('tplink_client_online', 'Client currently connected (1) or recently seen offline (0)')
        info = InfoMetricFamily('tplink_client', 'Client details', labels=CLIENT_LABELS)
        down = gauge('tplink_client_download_bytes_per_second', 'Current download rate')
        up = gauge('tplink_client_upload_bytes_per_second', 'Current upload rate')
        router_counter = gauge('tplink_client_router_traffic_bytes', 'Raw trafficUsage counter reported by the router')
        tx_rate = gauge('tplink_client_link_tx_bits_per_second', 'Wi-Fi link rate router to client')
        rx_rate = gauge('tplink_client_link_rx_bits_per_second', 'Wi-Fi link rate client to router')
        signal = gauge('tplink_client_signal_dbm', 'Wi-Fi signal strength')
        connected = gauge('tplink_client_connected_seconds', 'Duration of the current connection')
        # Router per-station counters; they reset when the client reconnects (rate() handles that).
        # Verified on AX10 v3 fw 1.3.4: rxpkts rose by the packet count of a LAN transfer sent TO the client.
        # Includes local (device-to-device) Wi-Fi traffic, unlike trafficUsage.
        tx_pkts = CounterMetricFamily('tplink_client_wifi_tx_packets', 'Wi-Fi packets sent by the client (router txpkts)',
                                      labels=CLIENT_LABELS)
        rx_pkts = CounterMetricFamily('tplink_client_wifi_rx_packets',
                                      'Wi-Fi packets delivered to the client (router rxpkts)', labels=CLIENT_LABELS)
        local = gauge('tplink_client_local_transfer_likely',
                      'Many Wi-Fi packets but little internet traffic: probably a device-to-device transfer')
        clients_by_conn = {}

        for client in clients:
            labels = client_labels(client)
            online.add_metric(labels, 1)
            info.add_metric(labels, {'ip': client.ip, 'conn': client.conn, 'device_type': client.device_type,
                                     'guest': 'true' if client.guest else 'false'})
            clients_by_conn[client.conn] = clients_by_conn.get(client.conn, 0) + 1
            for family, value in ((down, client.down_bytes_per_sec), (up, client.up_bytes_per_sec),
                                  (router_counter, client.traffic_bytes), (signal, client.signal_dbm),
                                  (connected, client.online_seconds), (tx_pkts, client.tx_packets),
                                  (rx_pkts, client.rx_packets)):
                if value is not None:
                    family.add_metric(labels, value)
            likely = local_transfer_likely(client)
            if likely is not None:
                local.add_metric(labels, 1 if likely else 0)
            if client.tx_rate_kbps:
                tx_rate.add_metric(labels, client.tx_rate_kbps * 1000)
            if client.rx_rate_kbps:
                rx_rate.add_metric(labels, client.rx_rate_kbps * 1000)

        for mac, row in known.items():
            if mac not in online_macs:
                online.add_metric([mac, row['device'], row['device_name'] or row['device']], 0)

        by_conn = GaugeMetricFamily('tplink_router_clients', 'Connected clients by connection', labels=['conn'])
        for conn, count in sorted(clients_by_conn.items()):
            by_conn.add_metric([conn], count)

        yield from (online, info, down, up, router_counter, tx_rate, rx_rate, signal, connected, tx_pkts, rx_pkts,
                    local, by_conn)
