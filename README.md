# TP-Link Archer AX10 dashboard

Per-device network usage for a TP-Link Archer AX10, with a local web UI and a Grafana dashboard. Both require a login. Everything runs in Docker (or Podman) with one `docker compose up`.

All numbers come from the router's own admin API. Nothing is measured on the machine that runs the stack.

## Why this exists

The AX10's own admin page shows who is connected right now and their live speed, but it keeps no history. You cannot answer "how much data did the phone use today?", "which device used the most this week?" or "when did the TV connect?" from it. It also allows only one admin login at a time and offers no export, no SNMP and no way to install anything on the router.

This project fills that gap without touching the router's configuration:

- **Read-only.** It only reads the same data the router's web page shows, using the router's own encrypted admin API. It never changes settings.
- **History.** It polls every 15 seconds and keeps 60 days of per-device usage, connection sessions and router health.
- **Two views.** A small local web UI for quick answers on any phone or laptop, and Grafana for graphs over any time range.
- **Private by default.** Both views require a login. The router password stays in a local `.env` file, and the Wi-Fi passwords the router returns in its status response are never stored or logged.
- **Runs anywhere Docker runs.** A home server, NAS, Raspberry Pi class machine or a laptop on the same network.

## What you get

| | Local UI (port 8080) | Grafana (port 3000) |
|---|---|---|
| Router status: internet, WAN IP, DNS, uptime, CPU, memory, Wi-Fi bands | Yes | Yes |
| Devices online now, connection type, signal, link rate, connected since | Yes | Yes |
| Live download / upload rate per device | Yes | Yes (history) |
| Internet usage per device: today, 24 h, 7 d, 30 d, 60 d | Yes | Yes (any range) |
| Download vs upload over time, all devices or one device | Yes (last 24 h) | Yes (follows the time picker) |
| Hourly and daily usage per device | Yes (device detail) | Yes |
| Connection history (when each device connected and disconnected) | Yes | Yes (timeline) |
| Local Wi-Fi activity and "local transfer" indicator | Yes | Yes |
| Merge MAC addresses that belong to one phone | Yes | Uses the merge |
| Pause collection to use the router's own admin page | Yes | |

## Architecture

```
Archer AX10 (192.168.0.1)
      ^  encrypted admin API, polled every 15 s, read-only
      |
 collector  (Python)  -- SQLite history (/data) --> Local UI   :8080  (login)
      |  /metrics inside the compose network only (not published)
      v
 Prometheus (60 day retention, not published)
      |
      v
 Grafana                                         --> Dashboard :3000  (login)
```

- `collector/` logs in to the router with [tplinkrouterc6u](https://github.com/AlexandrErohin/TP-Link-Archer-C6U), stores history in SQLite, serves the local UI and exposes Prometheus metrics.
- `prometheus/` scrapes the collector. Neither Prometheus nor the metrics port is published; only containers in the compose network reach them. (A separate internal-only network was tried and dropped: on Podman it intermittently left the outbound bridge without IP forwarding, cutting the collector off from the router.)
- `grafana/` is provisioned with the Prometheus data source and the dashboard. Every panel follows the time picker; graph resolution scales with the range (about 1 minute per point for 30 minutes, about 15 minutes for 24 hours). The daily panel uses UTC days, so pick 7 days or more. Dashboards are read-only in the UI; edit `grafana/build_dashboard.py` instead (see Development).

## Getting started

### 1. Requirements

| Requirement | Why |
|---|---|
| TP-Link Archer AX10 (tested: v3.0, firmware 1.3.4) | The collector speaks this router's encrypted admin API |
| The router's **local admin password** | The collector logs in like the web page does. A TP-Link ID (email) login does not work |
| Docker with Compose v2, or Podman 5+ with `podman compose` | Runs the collector, Prometheus and Grafana |
| About 1 GB of free memory and 1 GB of disk | Prometheus and Grafana; 60 days of history is small |
| The host can reach the router (default `http://192.168.0.1`) | The collector polls it every 15 seconds |
| The host stays on | History is only recorded while the collector runs |

On macOS or Windows, Docker Desktop and Podman run containers in a VM. Give that VM at least 4 GB of memory; with 2 GB, image builds can fail with `unexpected EOF`. With Podman: `podman machine stop && podman machine set --memory 4096 && podman machine start` (this restarts every container in the VM).

### 2. Get the code

```bash
git clone https://github.com/amarrnathh/tpflink_ax10_dashboard.git
cd tpflink_ax10_dashboard
```

### 3. Create `.env`

```bash
cp .env.example .env
chmod 600 .env        # only your user can read it; it holds the router password
```

Edit `.env` and set the **required** values:

| Variable | Required | What to put | Why |
|---|---|---|---|
| `ROUTER_PASSWORD` | Yes | The password you type at `http://192.168.0.1` (Local Password) | The collector logs in to read device data |
| `DASHBOARD_USERNAME` | Yes | Any username, for example `admin` | Login for the local UI and Grafana |
| `DASHBOARD_PASSWORD` | Yes | At least 12 characters, different from `ROUTER_PASSWORD` | Keeps the dashboards from being open to everyone on your Wi-Fi |
| `TZ` | Recommended | Your time zone, for example `Asia/Kolkata` | Defines "today" and hourly buckets. Default is UTC |
| `ROUTER_HOST` | Only if different | `http://<router IP>` | Default is `http://192.168.0.1` |
| `ROUTER_USERNAME` | Rarely | `admin` | The AX10 local login user is `admin` |

Generate a strong dashboard password:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(15))"
```

Values are read by Docker Compose: no quotes, no spaces around `=`, and write a literal `$` as `$$`. The collector refuses to start with a clear message if a required value is missing or too short (`docker compose logs collector`).

Optional settings (ports, retention, polling, binding) are listed under [Configuration](#configuration).

### 4. Start

```bash
docker compose up -d --build        # or: podman compose up -d --build
```

The first build downloads the images and takes a few minutes. Later starts take seconds.

### 5. Check it is working

```bash
docker compose ps                   # collector should become "healthy" within about a minute
docker compose logs collector       # expect "Logged in to router"
```

Then open, from any device on the network:

- **Local UI:** `http://<host>:8080`
- **Grafana:** `http://<host>:3000` (opens the AX10 dashboard after login)

`<host>` is the IP of the machine running the stack, or `127.0.0.1` on that machine. Both use `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD`.

Data appears on the first poll. Usage totals start from zero: bytes a device used before the collector first saw it are not counted (see [What the numbers mean](#what-the-numbers-mean-read-this)).

### 6. Before using the router's own admin page

The router allows only one admin login. Click **Pause 15 min** in the local UI first, otherwise your browser login and the collector keep signing each other out. See [Router login conflict](#router-login-conflict).

### Stop or update

```bash
docker compose down                 # stop; history is kept in volumes
git pull && docker compose up -d --build   # update to the latest version
```

## Authentication

Nothing is open without a login.

- **Local UI**: session cookie (HttpOnly, SameSite=Strict), CSRF tokens on every change, 5 failed logins per IP lock that IP out for 15 minutes, sessions expire after `SESSION_HOURS` (default 12). Changing `DASHBOARD_PASSWORD` and restarting signs everyone out.
  - With Podman or Docker Desktop on macOS/Windows, every browser arrives from the VM gateway address, so the lockout applies to everyone at once: 5 wrong passwords from any device lock the UI for 15 minutes. Docker on Linux keeps the real client IP.
- **Grafana**: anonymous access, sign-up, basic auth on the API, public dashboards, external snapshots and embedding are all disabled.
- **Prometheus and the metrics endpoint** are not published at all; only Grafana can query them.
- `DASHBOARD_PASSWORD` must be at least 12 characters and must differ from `ROUTER_PASSWORD`.

### Changing the dashboard password

The local UI picks up a new `DASHBOARD_PASSWORD` on restart:

```bash
docker compose up -d collector
```

Grafana only reads `GF_SECURITY_ADMIN_PASSWORD` the first time it starts (when its volume is empty). After that, change it inside Grafana (profile, Change password) or reset it:

```bash
docker compose exec grafana grafana cli admin reset-admin-password '<new password>'
```

### HTTPS

The stack serves plain HTTP and is meant for your home LAN. Do not port-forward 8080 or 3000 to the internet. To serve it beyond the LAN, put it behind a reverse proxy with TLS and set `COOKIE_SECURE=true`. To restrict it to the host itself, set `BIND_ADDRESS=127.0.0.1`.

## What the numbers mean (read this)

These limits come from the router firmware (Archer AX10 v3, firmware 1.3.4), not from this project.

1. **Usage is internet traffic only.** The router's per-device counter (`trafficUsage`) does not count transfers between your own devices. Tested: 150 MB sent from one Wi-Fi device to another moved the receiver's counter by 29 KB.
2. **Download vs upload is estimated.** The router keeps one combined byte counter per device. Each 15 s poll the new bytes are split using the router's live download and upload rates at that moment. Totals are exact; the split is approximate, and short bursts between polls can be attributed to the wrong side.
3. **Local transfers show as Wi-Fi activity, in packets.** The router's Wi-Fi packet counters do include device-to-device traffic. "Local transfer" is flagged when a device moves at least 300 packets/s while its internet traffic is under 100 bytes per packet. It tells you that a local transfer is happening, not which device is on the other end; the router does not expose that.
4. **Wired-to-wired traffic is invisible** (it is switched in hardware).
5. **First sighting is a baseline.** When a device is first seen, bytes it used before the collector started are not counted, because there is no way to know when they were used.
6. **Gaps.** While collection is paused or the router session is lost, usage is still counted (the router counter keeps growing) but is attributed to the hour collection resumed. Live graphs show a gap.

## Phones with private (random) MAC addresses

Android and iOS use a different MAC per Wi-Fi network and may rotate it, so one phone can show up as several devices. History is always stored per MAC; MACs are grouped into one device on top of that, so grouping can be undone without losing data.

A new private MAC is linked automatically only when it is unambiguous:

- **Same hostname** as exactly one known device that is offline at the time (two devices online at once with one name are treated as two devices).
- **Same IP** that another private MAC released within the last 15 minutes. IP alone is not trusted beyond that, because the router hands free IPs to other devices.

Everything else is done by hand: open a device in the local UI, pick "Same physical device as", and click Merge. Each MAC row shows whether it was linked automatically or manually and has an Unlink button. Grafana's Device picker and panels follow the same grouping (the `device` label).

## Router login conflict

The router allows one admin session at a time. When the collector is running, logging in to `http://192.168.0.1` in a browser signs the collector out, and the collector waits `RELOGIN_BACKOFF` (default 5 minutes) before logging back in.

To use the router's admin page without interference, click **Pause 15 min** in the local UI first. That logs the collector out and stops polling until you resume or the time runs out.

A wrong `ROUTER_PASSWORD` makes the collector wait `AUTH_FAIL_BACKOFF` (default 15 minutes) between attempts, to stay clear of the router's login lockout.

## Configuration

All settings live in `.env`; [.env.example](.env.example) lists every one with comments. After changing `.env`, run `docker compose up -d` to apply it.

| Variable | Default | Purpose | When to change it |
|---|---|---|---|
| `ROUTER_HOST` | `http://192.168.0.1` | Router address | Router uses a different IP |
| `ROUTER_USERNAME` | `admin` | Router local login user | Almost never |
| `ROUTER_PASSWORD` | required | Router local admin password | Always set |
| `DASHBOARD_USERNAME` / `DASHBOARD_PASSWORD` | required | Login for the local UI and Grafana | Always set |
| `TZ` | `UTC` | Time zone for "today" and hourly/daily buckets | Set to your zone |
| `RETENTION_DAYS` | `60` | History kept in SQLite and Prometheus | Want more or less history |
| `POLL_INTERVAL` | `15` | Seconds between router polls (minimum 5) | Lower for finer live data, higher for less router load |
| `BIND_ADDRESS` | `0.0.0.0` | Interface ports 8080 and 3000 listen on | `127.0.0.1` to allow only the host itself |
| `UI_PORT` / `GRAFANA_PORT` | `8080` / `3000` | Published ports | Port already in use |
| `RELOGIN_BACKOFF` | `300` | Seconds to wait after a browser login takes the router session | Shorter if you rarely use the router page |
| `AUTH_FAIL_BACKOFF` | `900` | Seconds to wait after a rejected router password | Keep high; protects against router lockout |
| `SESSION_HOURS` | `12` | Local UI sign-in lifetime | Personal preference |
| `COOKIE_SECURE` | `false` | Send login cookies over HTTPS only | `true` behind an HTTPS reverse proxy |
| `ROUTER_CLIENT` | `sg` | Router login scheme. `sg` matches AX10 v3 firmware 1.3.x | `auto` only if login fails on other firmware; it tries several schemes and can trigger the router's lockout |

## Operations

```bash
docker compose ps                       # status; collector has a health check
docker compose logs -f collector        # login, backoff and error messages
docker compose up -d --build            # apply code or .env changes
docker compose down                     # stop (keeps history)
docker compose down -v                  # stop and DELETE all history
```

Data lives in three named volumes: `collector-data` (SQLite history and the UI session key), `prometheus-data` and `grafana-data`. Back up `collector-data` if you care about usage history.

The collector never logs router responses: the router's status response contains every Wi-Fi password in plain text. Only an explicit list of fields is read from it.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Banner "login rejected" | Wrong `ROUTER_PASSWORD`, or a TP-Link ID email used instead of the local password |
| Banner "router session lost" | Someone logged in to 192.168.0.1 in a browser. Use Pause next time |
| Banner "router unreachable" | Host cannot reach `ROUTER_HOST` |
| Grafana panels empty | Collector not polling (see above) or range shorter than the data collected so far |
| Grafana rejects the new password | Grafana keeps the first password; see "Changing the dashboard password" |
| One phone appears several times | Private MAC addresses; merge them in the local UI |

## Development

```bash
cd collector
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/pytest -q tests
```

The Grafana dashboard JSON is generated. Edit `grafana/build_dashboard.py`, then:

```bash
python3 grafana/build_dashboard.py > grafana/dashboards/ax10.json
docker compose restart grafana
```
