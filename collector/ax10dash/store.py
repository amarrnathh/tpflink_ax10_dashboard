"""SQLite history: devices, connection sessions, and hourly usage.

Usage comes from the router's per-client trafficUsage byte counter (download and
upload combined). Only increases between polls are recorded; when the counter goes
backwards (router reboot or reconnect) the new value is counted as fresh usage.
The first time a device is ever seen its existing counter is a baseline, because we
cannot know when those bytes were used.

The router has no separate download/upload byte counters. Each poll's byte delta is
split using the router's live download/upload rates sampled at that poll, so the
total is exact and the download/upload split is an estimate. When both rates read
zero, the device's running split is used (50/50 for a device with no history).

Phones use private (randomized) MAC addresses, so one phone can appear under several
MACs. History is always stored per MAC; the aliases table groups MACs into one device
at query time, so any link can be undone without rewriting history. A newly seen
private MAC is linked automatically only when the evidence is unambiguous:
  * hostname: same non-generic hostname as a known device that is currently offline
    (two devices online at once with one hostname are two devices);
  * ip: it received the IP that another private MAC released within IP_LINK_WINDOW.
    IP alone is not used, because the router reassigns free IPs to other devices.
Everything else is linked manually from the UI.
"""
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    mac TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    device_type TEXT NOT NULL DEFAULT '',
    conn TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    guest INTEGER NOT NULL DEFAULT 0,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    online INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    down_bytes INTEGER NOT NULL DEFAULT 0,
    up_bytes INTEGER NOT NULL DEFAULT 0,
    last_counter INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mac TEXT NOT NULL,
    started_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    ended_at INTEGER,
    bytes INTEGER NOT NULL DEFAULT 0,
    down_bytes INTEGER NOT NULL DEFAULT 0,
    up_bytes INTEGER NOT NULL DEFAULT 0,
    ip TEXT NOT NULL DEFAULT '',
    conn TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS sessions_mac ON sessions (mac, started_at);
CREATE INDEX IF NOT EXISTS sessions_open ON sessions (mac) WHERE ended_at IS NULL;
CREATE TABLE IF NOT EXISTS usage_hourly (
    mac TEXT NOT NULL,
    hour INTEGER NOT NULL,
    bytes INTEGER NOT NULL DEFAULT 0,
    down_bytes INTEGER NOT NULL DEFAULT 0,
    up_bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (mac, hour)
);
CREATE INDEX IF NOT EXISTS usage_hour ON usage_hourly (hour);
CREATE TABLE IF NOT EXISTS aliases (
    mac TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    reason TEXT NOT NULL,
    linked_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS aliases_device ON aliases (device);
"""

IP_LINK_WINDOW = 900
GENERIC_NAMES = {'', '*', 'network device', 'unknown', 'localhost', 'android', 'iphone', 'ipad', 'espressif'}
SUM_FIELDS = ('total_bytes', 'down_bytes', 'up_bytes', 'today_bytes', 'last24h_bytes', 'last24h_down',
              'last24h_up', 'last7d_bytes', 'last30d_bytes', 'retained_bytes')


def is_private_mac(mac: str) -> bool:
    """Locally administered bit set: a randomized address, not the hardware MAC."""
    try:
        return bool(int(mac[:2], 16) & 0x02)
    except ValueError:
        return False


def meaningful_name(name: str | None) -> bool:
    return (name or '').strip().lower() not in GENERIC_NAMES


class LinkError(Exception):
    pass

# Columns added after the first release; created on databases that predate them.
ADDED_COLUMNS = [(table, column) for table in ('devices', 'sessions', 'usage_hourly')
                 for column in ('down_bytes', 'up_bytes')]


def split_bytes(delta: int, down_rate, up_rate, prior_down: int, prior_up: int) -> tuple[int, int]:
    down_rate = max(down_rate or 0, 0)
    up_rate = max(up_rate or 0, 0)
    if down_rate + up_rate > 0:
        down = round(delta * down_rate / (down_rate + up_rate))
    elif prior_down + prior_up > 0:
        down = round(delta * prior_down / (prior_down + prior_up))
    else:
        down = delta // 2
    return down, delta - down


class Store:
    def __init__(self, path, timezone: str = 'UTC', session_gap: int = 120, retention_days: int = 60):
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute('PRAGMA journal_mode=WAL')
        self._db.execute('PRAGMA synchronous=NORMAL')
        self._db.executescript(SCHEMA)
        for table, column in ADDED_COLUMNS:
            existing = {r['name'] for r in self._db.execute(f'PRAGMA table_info({table})')}
            if column not in existing:
                self._db.execute(f'ALTER TABLE {table} ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0')
        self._lock = threading.Lock()
        self._tz = ZoneInfo(timezone)
        # Implied connect time (now - onlineTime) may drift by poll jitter; beyond this it is a new session.
        self._session_gap = session_gap
        self._retention = retention_days * 86400
        self._last_prune = 0.0

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _hour_start(self, ts: int) -> int:
        """Start of the local-time hour containing ts (handles half-hour offsets such as IST)."""
        offset = int(datetime.fromtimestamp(ts, self._tz).utcoffset().total_seconds())
        return ts - (ts + offset) % 3600

    def record(self, clients, now: float) -> None:
        ts = int(now)
        hour = self._hour_start(ts)
        seen = {client.mac for client in clients}
        with self._lock, self._db:
            # Departed MACs go offline first, so a phone that swapped MAC between polls can be linked.
            online_macs = [r['mac'] for r in self._db.execute('SELECT mac FROM devices WHERE online = 1')]
            for mac in online_macs:
                if mac not in seen:
                    self._db.execute('UPDATE devices SET online = 0 WHERE mac = ?', (mac,))
                    self._db.execute('UPDATE sessions SET ended_at = last_seen WHERE mac = ? AND ended_at IS NULL',
                                     (mac,))
            for client in clients:
                self._record_client(client, ts, hour)
            if now - self._last_prune > 3600:
                self._prune(ts)
                self._last_prune = now

    def _prune(self, ts: int) -> None:
        cutoff = ts - self._retention
        self._db.execute('DELETE FROM usage_hourly WHERE hour < ?', (cutoff,))
        self._db.execute('DELETE FROM sessions WHERE ended_at IS NOT NULL AND ended_at < ?', (cutoff,))
        self._db.execute('DELETE FROM devices WHERE online = 0 AND last_seen < ?', (cutoff,))
        self._db.execute('DELETE FROM aliases WHERE mac NOT IN (SELECT mac FROM devices) '
                         'OR device NOT IN (SELECT mac FROM devices)')

    def _record_client(self, client, ts: int, hour: int) -> None:
        db = self._db
        device = db.execute('SELECT * FROM devices WHERE mac = ?', (client.mac,)).fetchone()
        counter = client.traffic_bytes

        delta = 0
        if device is not None and counter is not None and device['last_counter'] is not None:
            previous = device['last_counter']
            delta = counter - previous if counter >= previous else counter
        prior_down = device['down_bytes'] if device is not None else 0
        prior_up = device['up_bytes'] if device is not None else 0
        down, up = split_bytes(delta, client.down_bytes_per_sec, client.up_bytes_per_sec, prior_down, prior_up)

        started_at = ts - int(client.online_seconds) if client.online_seconds else ts
        session = db.execute('SELECT * FROM sessions WHERE mac = ? AND ended_at IS NULL', (client.mac,)).fetchone()
        if session is not None and abs(session['started_at'] - started_at) > self._session_gap:
            db.execute('UPDATE sessions SET ended_at = last_seen WHERE id = ?', (session['id'],))
            session = None
        if session is None:
            db.execute('INSERT INTO sessions (mac, started_at, last_seen, bytes, down_bytes, up_bytes, ip, conn) '
                       'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (client.mac, started_at, ts, delta, down, up, client.ip, client.conn))
        else:
            db.execute('UPDATE sessions SET last_seen = ?, bytes = bytes + ?, down_bytes = down_bytes + ?, '
                       'up_bytes = up_bytes + ?, ip = ?, conn = ? WHERE id = ?',
                       (ts, delta, down, up, client.ip, client.conn, session['id']))

        if device is None:
            db.execute(
                'INSERT INTO devices (mac, name, device_type, conn, ip, guest, first_seen, last_seen, online, '
                'total_bytes, last_counter) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?)',
                (client.mac, client.name, client.device_type, client.conn, client.ip, int(client.guest),
                 min(started_at, ts), ts, counter))
            self._auto_link(client, ts)
        else:
            db.execute(
                'UPDATE devices SET name = ?, device_type = ?, conn = ?, ip = ?, guest = ?, last_seen = ?, '
                'online = 1, total_bytes = total_bytes + ?, down_bytes = down_bytes + ?, up_bytes = up_bytes + ?, '
                'last_counter = COALESCE(?, last_counter) WHERE mac = ?',
                (client.name or device['name'], client.device_type or device['device_type'], client.conn,
                 client.ip or device['ip'], int(client.guest), ts, delta, down, up, counter, client.mac))

        if delta > 0:
            db.execute('INSERT INTO usage_hourly (mac, hour, bytes, down_bytes, up_bytes) VALUES (?, ?, ?, ?, ?) '
                       'ON CONFLICT (mac, hour) DO UPDATE SET bytes = bytes + excluded.bytes, '
                       'down_bytes = down_bytes + excluded.down_bytes, up_bytes = up_bytes + excluded.up_bytes',
                       (client.mac, hour, delta, down, up))

    # --- device identity ---------------------------------------------------------------

    def _canonical(self, mac: str) -> str:
        row = self._db.execute('SELECT device FROM aliases WHERE mac = ?', (mac,)).fetchone()
        return row['device'] if row else mac

    def _members(self, device: str) -> list[str]:
        return [device] + [r['mac'] for r in self._db.execute(
            'SELECT mac FROM aliases WHERE device = ? ORDER BY linked_at', (device,))]

    def _group_online(self, device: str, exclude: str) -> bool:
        macs = [m for m in self._members(device) if m != exclude]
        marks = ','.join('?' * len(macs))
        return self._db.execute(f'SELECT 1 FROM devices WHERE online = 1 AND mac IN ({marks})', macs).fetchone() \
            is not None

    def _single_group(self, macs) -> str | None:
        groups = {self._canonical(m) for m in macs}
        return groups.pop() if len(groups) == 1 else None

    def _link(self, mac: str, target: str, reason: str, ts: int) -> None:
        self._db.execute('UPDATE aliases SET device = ? WHERE device = ?', (target, mac))
        self._db.execute('INSERT OR REPLACE INTO aliases (mac, device, reason, linked_at) VALUES (?, ?, ?, ?)',
                         (mac, target, reason, ts))

    def _auto_link(self, client, ts: int) -> None:
        if not is_private_mac(client.mac):
            return
        db = self._db
        if meaningful_name(client.name):
            rows = db.execute('SELECT mac FROM devices WHERE mac != ? AND lower(name) = lower(?)',
                              (client.mac, client.name.strip())).fetchall()
            if rows:
                target = self._single_group(r['mac'] for r in rows)
                if target and not self._group_online(target, exclude=client.mac):
                    self._link(client.mac, target, 'hostname', ts)
                return
        if not client.ip:
            return
        rows = db.execute('SELECT mac, name FROM devices WHERE mac != ? AND ip = ? AND online = 0 AND last_seen >= ?',
                          (client.mac, client.ip, ts - IP_LINK_WINDOW)).fetchall()
        rows = [r for r in rows if is_private_mac(r['mac']) and not (
            meaningful_name(client.name) and meaningful_name(r['name']) and client.name != r['name'])]
        target = self._single_group(r['mac'] for r in rows) if rows else None
        if target and not self._group_online(target, exclude=client.mac):
            self._link(client.mac, target, 'ip', ts)

    def link(self, mac: str, target: str, now: float | None = None) -> str:
        """Merge the device containing mac into the device containing target. Returns the target device."""
        with self._lock, self._db:
            for m in (mac, target):
                if self._db.execute('SELECT 1 FROM devices WHERE mac = ?', (m,)).fetchone() is None:
                    raise LinkError(f'unknown device {m}')
            source, dest = self._canonical(mac), self._canonical(target)
            if source == dest:
                raise LinkError('already the same device')
            self._link(source, dest, 'manual', int(now or time.time()))
            return dest

    def unlink(self, mac: str) -> bool:
        with self._lock, self._db:
            return self._db.execute('DELETE FROM aliases WHERE mac = ?', (mac,)).rowcount > 0

    def resolve(self, mac: str) -> str:
        with self._lock:
            return self._canonical(mac)

    # --- queries -------------------------------------------------------------------------

    def mark_all_offline(self) -> None:
        """Used when the collector stops observing (shutdown), so sessions are not left open forever."""
        with self._lock, self._db:
            self._db.execute('UPDATE devices SET online = 0')
            self._db.execute('UPDATE sessions SET ended_at = last_seen WHERE ended_at IS NULL')

    def _local_midnight(self, now: float) -> int:
        local = datetime.fromtimestamp(now, self._tz)
        return int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

    def _mac_rows(self, now: float) -> list[dict]:
        """One row per MAC with usage windows, plus its device (group) id and display name."""
        params = {'today': self._local_midnight(now), 'h24': self._hour_start(int(now)) - 23 * 3600,
                  'd7': now - 7 * 86400, 'd30': now - 30 * 86400, 'dret': now - self._retention}
        sql = """
            SELECT d.*, COALESCE(a.device, d.mac) AS device, a.reason AS link_reason,
                   COALESCE(SUM(CASE WHEN u.hour >= :today THEN u.bytes END), 0) AS today_bytes,
                   COALESCE(SUM(CASE WHEN u.hour >= :h24 THEN u.bytes END), 0) AS last24h_bytes,
                   COALESCE(SUM(CASE WHEN u.hour >= :h24 THEN u.down_bytes END), 0) AS last24h_down,
                   COALESCE(SUM(CASE WHEN u.hour >= :h24 THEN u.up_bytes END), 0) AS last24h_up,
                   COALESCE(SUM(CASE WHEN u.hour >= :d7 THEN u.bytes END), 0) AS last7d_bytes,
                   COALESCE(SUM(CASE WHEN u.hour >= :d30 THEN u.bytes END), 0) AS last30d_bytes,
                   COALESCE(SUM(u.bytes), 0) AS retained_bytes,
                   (SELECT started_at FROM sessions s WHERE s.mac = d.mac AND s.ended_at IS NULL) AS connected_since,
                   (SELECT bytes FROM sessions s WHERE s.mac = d.mac AND s.ended_at IS NULL) AS session_bytes
            FROM devices d
            LEFT JOIN aliases a ON a.mac = d.mac
            LEFT JOIN usage_hourly u ON u.mac = d.mac AND u.hour >= :dret
            GROUP BY d.mac
        """
        rows = [dict(r) for r in self._db.execute(sql, params)]
        by_device = {}
        for row in rows:
            row.pop('last_counter', None)
            row['private'] = is_private_mac(row['mac'])
            by_device.setdefault(row['device'], []).append(row)
        for device, members in by_device.items():
            members.sort(key=lambda r: (r['mac'] != device, -r['last_seen']))
            name = next((r['name'] for r in members if meaningful_name(r['name'])), members[0]['name'] or device)
            for row in members:
                row['device_name'] = name
        # Generic or duplicate names (e.g. two "network device") get a stable MAC suffix so they can be told apart.
        name_counts = {}
        for members in by_device.values():
            key = members[0]['device_name'].strip().lower()
            name_counts[key] = name_counts.get(key, 0) + 1
        for device, members in by_device.items():
            name = members[0]['device_name']
            if not meaningful_name(name) or name_counts[name.strip().lower()] > 1:
                name = f'{name.strip() or "Unknown"} ({device[-5:]})'
                for row in members:
                    row['device_name'] = name
        return rows

    def mac_rows(self, now: float | None = None, since_days: int | None = None) -> list[dict]:
        now = now or time.time()
        with self._lock:
            rows = self._mac_rows(now)
        if since_days is not None:
            rows = [r for r in rows if r['online'] or r['last_seen'] >= now - since_days * 86400]
        return rows

    def devices(self, now: float | None = None, since_days: int | None = None) -> list[dict]:
        """One row per device, merging every MAC linked to it. 'mac' is the device id."""
        now = now or time.time()
        with self._lock:
            rows = self._mac_rows(now)
        groups = {}
        for row in rows:
            groups.setdefault(row['device'], []).append(row)
        result = []
        for device, members in groups.items():
            online = [r for r in members if r['online']]
            if since_days is not None and not online and max(r['last_seen'] for r in members) < now - since_days * 86400:
                continue
            latest = max(online or members, key=lambda r: r['last_seen'])
            merged = {field: sum(r[field] for r in members) for field in SUM_FIELDS}
            merged.update(
                mac=device, name=members[0]['device_name'], ip=latest['ip'], conn=latest['conn'],
                device_type=next((r['device_type'] for r in members if r['device_type']), ''),
                guest=latest['guest'], online=1 if online else 0,
                first_seen=min(r['first_seen'] for r in members), last_seen=max(r['last_seen'] for r in members),
                connected_since=min((r['connected_since'] for r in online if r['connected_since']), default=None),
                session_bytes=sum(r['session_bytes'] or 0 for r in online) if online else None,
                macs=[{k: r[k] for k in ('mac', 'name', 'ip', 'conn', 'online', 'first_seen', 'last_seen',
                                         'total_bytes', 'private', 'link_reason')} for r in members],
            )
            result.append(merged)
        return result

    def device(self, mac: str) -> dict | None:
        device = self.resolve(mac)
        return next((d for d in self.devices() if d['mac'] == device), None)

    def _macs_for(self, mac: str | None) -> list[str] | None:
        if mac is None:
            return None
        with self._lock:
            return self._members(self._canonical(mac))

    def hourly(self, mac: str | None, now: float, hours: int = 48) -> list[dict]:
        """Hourly buckets for one device (all its MACs), or summed over all devices when mac is None."""
        current = self._hour_start(int(now))
        start = current - (hours - 1) * 3600
        macs = self._macs_for(mac)
        sql = 'SELECT hour, SUM(bytes) AS bytes, SUM(down_bytes) AS down, SUM(up_bytes) AS up FROM usage_hourly ' \
              'WHERE hour >= ?'
        params = [start]
        if macs is not None:
            sql += f' AND mac IN ({",".join("?" * len(macs))})'
            params += macs
        with self._lock:
            rows = {r['hour']: r for r in self._db.execute(sql + ' GROUP BY hour', params)}
        empty = {'bytes': 0, 'down': 0, 'up': 0}
        return [{'start': h, **{k: (rows[h][k] if h in rows else 0) for k in empty}}
                for h in range(start, current + 1, 3600)]

    @property
    def retention_days(self) -> int:
        return self._retention // 86400

    def daily(self, mac: str, now: float, days: int = 30) -> list[dict]:
        today = datetime.fromtimestamp(now, self._tz).date()
        first = today - timedelta(days=days - 1)
        start = int(datetime(first.year, first.month, first.day, tzinfo=self._tz).timestamp())
        buckets = {first + timedelta(days=i): 0 for i in range(days)}
        macs = self._macs_for(mac)
        with self._lock:
            rows = self._db.execute(f'SELECT hour, bytes FROM usage_hourly WHERE hour >= ? '
                                    f'AND mac IN ({",".join("?" * len(macs))})', [start, *macs]).fetchall()
        for row in rows:
            day = datetime.fromtimestamp(row['hour'], self._tz).date()
            if day in buckets:
                buckets[day] += row['bytes']
        return [{'date': d.isoformat(), 'bytes': b} for d, b in buckets.items()]

    def sessions(self, mac: str, limit: int = 50) -> list[dict]:
        macs = self._macs_for(mac)
        with self._lock:
            return [dict(r) for r in self._db.execute(
                'SELECT mac, started_at, last_seen, ended_at, bytes, down_bytes, up_bytes, ip, conn FROM sessions '
                f'WHERE mac IN ({",".join("?" * len(macs))}) ORDER BY started_at DESC LIMIT ?', [*macs, limit])]
