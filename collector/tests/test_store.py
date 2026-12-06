import sqlite3

import pytest

from ax10dash.router import Client, parse_clients, parse_router
from ax10dash.store import Store, split_bytes

MAC = 'AA:BB:CC:DD:EE:01'


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / 'db.sqlite3', timezone='UTC', session_gap=120, retention_days=60)
    yield s
    s.close()


def client(counter, online, mac=MAC, down=None, up=None):
    return Client(mac=mac, name='phone', ip='192.168.0.10', conn='5G', traffic_bytes=counter, online_seconds=online,
                  down_bytes_per_sec=down, up_bytes_per_sec=up)


def test_first_sighting_is_baseline_then_deltas_are_counted(store):
    t = 1_800_000_000
    store.record([client(5_000_000, 600)], t)
    store.record([client(5_000_500, 615)], t + 15)
    store.record([client(5_001_500, 630)], t + 30)
    device = store.devices(t + 30)[0]
    assert device['total_bytes'] == 1_500
    assert device['session_bytes'] == 1_500


def test_counter_reset_counts_new_value_and_starts_new_session(store):
    t = 1_800_000_000
    store.record([client(10_000, 600)], t)
    store.record([client(12_000, 615)], t + 15)
    store.record([], t + 30)
    store.record([client(300, 10)], t + 600)
    device = store.devices(t + 600)[0]
    assert device['total_bytes'] == 2_000 + 300
    sessions = store.sessions(MAC)
    assert len(sessions) == 2
    assert sessions[1]['ended_at'] == t + 15
    assert sessions[0]['bytes'] == 300


def test_reconnect_detected_from_online_time_without_a_missed_poll(store):
    t = 1_800_000_000
    store.record([client(1_000, 5_000)], t)
    store.record([client(1_100, 30)], t + 15)
    assert len(store.sessions(MAC)) == 2


def test_retention_prunes_old_usage_and_departed_devices(store):
    t = 1_800_000_000
    store.record([client(0, 60), client(0, 60, mac='AA:BB:CC:DD:EE:02')], t)
    store.record([client(1_000, 75), client(500, 75, mac='AA:BB:CC:DD:EE:02')], t + 15)
    store.record([client(1_000, 75 + 61 * 86400)], t + 61 * 86400)
    macs = {d['mac'] for d in store.devices(t + 61 * 86400)}
    assert macs == {MAC}
    assert store.devices(t + 61 * 86400)[0]['retained_bytes'] == 0


def test_parsers_never_copy_wifi_passphrases():
    status = {
        'wireless_5g_psk_key': 'secret-wifi-key', 'iot_5g_psk_key': 'secret-iot-key', 'wireless_5g_enable': 'on',
        'wan_ipv4_ipaddr': '100.64.0.1', 'cpu_usage': 0.1, 'mem_usage': 0.3,
        'access_devices_wireless_host': [{'wire_type': '5G', 'macaddr': 'AA-BB-CC-DD-EE-01',
                                          'ipaddr': '192.168.0.10', 'hostname': 'phone'}],
    }
    smart = [{'mac': 'AA-BB-CC-DD-EE-01', 'deviceName': 'phone', 'onlineTime': 100.5, 'trafficUsage': 42,
              'downloadSpeed': 10, 'uploadSpeed': 5, 'signal': -50, 'deviceTag': '5G'},
             {'mac': 'AA-BB-CC-DD-EE-09', 'deviceName': 'gone', 'onlineTime': 0, 'trafficUsage': 1}]
    router = parse_router(status, {'internet_status': 'connected'}, None)
    clients = parse_clients(status, smart, None)
    assert 'secret' not in repr(router) + repr(clients)
    assert [c.mac for c in clients] == [MAC]
    assert clients[0].traffic_bytes == 42 and clients[0].signal_dbm == -50


def test_split_uses_live_rates_then_running_ratio():
    assert split_bytes(1_000, 300, 100, 0, 0) == (750, 250)
    assert split_bytes(1_000, 0, 0, 900, 100) == (900, 100)
    assert split_bytes(1_001, None, None, 0, 0) == (500, 501)


def test_download_upload_recorded_per_hour_and_sum_to_total(store):
    t = 1_800_000_000 - 1_800_000_000 % 3600
    store.record([client(0, 60, down=0, up=0)], t)
    store.record([client(4_000, 75, down=300, up=100)], t + 15)
    store.record([client(5_000, 90, down=0, up=0)], t + 30)
    hour = [p for p in store.hourly(MAC, t + 30, hours=2) if p['bytes']][0]
    assert (hour['down'], hour['up'], hour['bytes']) == (3_750, 1_250, 5_000)
    assert store.hourly(None, t + 30, hours=2)[-1] == hour


def test_hour_buckets_follow_local_half_hour_offset(tmp_path):
    s = Store(tmp_path / 'ist.sqlite3', timezone='Asia/Kolkata')
    local_hour = 1_800_000_000 - (1_800_000_000 + 19_800) % 3600
    assert s._hour_start(local_hour + 1_799) == local_hour
    s.close()


def test_existing_database_without_split_columns_is_upgraded(tmp_path):
    path = tmp_path / 'old.sqlite3'
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE devices (mac TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', device_type TEXT NOT NULL DEFAULT '',
            conn TEXT NOT NULL DEFAULT '', ip TEXT NOT NULL DEFAULT '', guest INTEGER NOT NULL DEFAULT 0,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, online INTEGER NOT NULL DEFAULT 0,
            total_bytes INTEGER NOT NULL DEFAULT 0, last_counter INTEGER);
        CREATE TABLE usage_hourly (mac TEXT NOT NULL, hour INTEGER NOT NULL, bytes INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (mac, hour));
        INSERT INTO devices VALUES ('AA:BB:CC:DD:EE:01', 'phone', '', '5G', '', 0, 1, 1, 0, 10, 100);
    """)
    db.close()
    s = Store(path)
    s.record([client(200, 60, down=1, up=1)], 1_800_000_000)
    assert s.device(MAC)['down_bytes'] == 50
    s.close()


P1, P2, P3 = '1A:00:00:00:00:01', '1A:00:00:00:00:02', '1A:00:00:00:00:03'


def phone(mac, counter, online, name='network device', ip='192.168.0.50'):
    return Client(mac=mac, name=name, ip=ip, conn='5G', traffic_bytes=counter, online_seconds=online)


def test_rotated_private_mac_reusing_ip_is_linked_and_usage_merged(store):
    t = 1_800_000_000
    store.record([phone(P1, 0, 60)], t)
    store.record([phone(P1, 1_000, 75)], t + 15)
    store.record([phone(P2, 0, 5)], t + 30)
    store.record([phone(P2, 500, 20)], t + 45)
    devices = store.devices(t + 45)
    assert len(devices) == 1
    assert devices[0]['mac'] == P1 and devices[0]['total_bytes'] == 1_500
    assert {m['mac']: m['link_reason'] for m in devices[0]['macs']} == {P1: None, P2: 'ip'}
    assert {r['device'] for r in store.mac_rows(t + 45)} == {P1}


def test_same_ip_after_window_or_while_online_is_not_linked(store):
    t = 1_800_000_000
    store.record([phone(P1, 0, 60)], t)
    store.record([], t + 15)
    store.record([phone(P2, 0, 5)], t + 15 + 3_600)
    store.record([phone(P2, 0, 20), phone(P3, 0, 5)], t + 3_630)
    assert len(store.devices(t + 3_630)) == 3


def test_hostname_links_only_when_known_device_is_offline(store):
    t = 1_800_000_000
    store.record([phone(P1, 0, 60, name='Amaranth-S25', ip='192.168.0.50')], t)
    store.record([phone(P1, 0, 75, name='Amaranth-S25'), phone(P2, 0, 5, name='Amaranth-S25', ip='192.168.0.60')],
                 t + 15)
    assert store.resolve(P2) == P2
    store.unlink(P2)
    store.record([], t + 30)
    store.record([phone(P3, 0, 5, name='amaranth-s25 ', ip='192.168.0.70')], t + 45)
    assert store.resolve(P3) == P3, 'two devices share the name, so the match is ambiguous'


def test_hostname_link_when_single_known_device_offline(store):
    t = 1_800_000_000
    store.record([phone(P1, 0, 60, name='Amaranth-S25', ip='192.168.0.50')], t)
    store.record([], t + 15)
    store.record([phone(P2, 0, 5, name='amaranth-s25', ip='192.168.0.70')], t + 86_400)
    assert store.resolve(P2) == P1
    assert store.device(P2)['macs'][1]['link_reason'] == 'hostname'


def test_manual_link_and_unlink_regroup_history(store):
    t = 1_800_000_000
    store.record([phone(P1, 0, 60, ip='192.168.0.50'), phone(P2, 0, 60, ip='192.168.0.60')], t)
    store.record([phone(P1, 100, 75, ip='192.168.0.50'), phone(P2, 200, 75, ip='192.168.0.60')], t + 15)
    assert store.link(P2, P1, now=t + 20) == P1
    assert [d['total_bytes'] for d in store.devices(t + 20)] == [300]
    assert sum(p['bytes'] for p in store.hourly(P1, t + 20, hours=2)) == 300
    assert store.unlink(P2)
    assert sorted(d['total_bytes'] for d in store.devices(t + 20)) == [100, 200]


def test_packet_rates_flag_local_transfer_but_not_streaming():
    from ax10dash.router import Snapshot, annotate_packet_rates, local_transfer_likely
    lan = Client(mac=MAC, name='pc', rx_packets=1_000, tx_packets=10)
    video = Client(mac=P1, name='tv', rx_packets=1_000, tx_packets=10)
    before = Snapshot(taken_at=100, router=None, clients=[lan, video])
    lan2 = Client(mac=MAC, name='pc', rx_packets=61_000, tx_packets=1_510, down_bytes_per_sec=0, up_bytes_per_sec=0)
    video2 = Client(mac=P1, name='tv', rx_packets=7_000, tx_packets=310,
                    down_bytes_per_sec=560_000, up_bytes_per_sec=5_000)
    annotate_packet_rates(before, Snapshot(taken_at=115, router=None, clients=[lan2, video2]))
    assert lan2.rx_pps == 4_000 and local_transfer_likely(lan2) is True
    assert local_transfer_likely(video2) is False


def test_generic_and_duplicate_names_get_mac_suffix(store):
    t = 1_800_000_000
    store.record([phone(P1, 0, 60, name='network device', ip='192.168.0.117'),
                  phone(P2, 0, 60, name='network device', ip='192.168.0.213'),
                  phone(P3, 0, 60, name='Living-Room-TV', ip='192.168.0.50')], t)
    names = {d['mac']: d['name'] for d in store.devices(t)}
    assert names == {P1: 'network device (00:01)', P2: 'network device (00:02)', P3: 'Living-Room-TV'}
    assert {r['device_name'] for r in store.mac_rows(t)} == set(names.values())
