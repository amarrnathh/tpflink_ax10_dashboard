'use strict';

const csrf = document.querySelector('meta[name="csrf-token"]').content;
const state = { data: null, sort: 'today_bytes', asc: false, filter: 'online', search: '', usageMac: '' };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function bytes(n) {
  if (n === null || n === undefined) return '–';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  let v = Number(n);
  while (v >= 1000 && i < units.length - 1) { v /= 1000; i++; }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`;
}

function rate(bytesPerSec) {
  if (bytesPerSec === null || bytesPerSec === undefined) return '–';
  const bits = Number(bytesPerSec) * 8;
  if (bits >= 1e6) return `${(bits / 1e6).toFixed(1)} Mbps`;
  if (bits >= 1e3) return `${(bits / 1e3).toFixed(1)} Kbps`;
  return `${bits.toFixed(0)} bps`;
}

function duration(seconds) {
  if (seconds === null || seconds === undefined) return '–';
  seconds = Math.max(0, Math.floor(seconds));
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return `${m}m`;
}

function when(ts) {
  if (!ts) return '–';
  return new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function connLabel(conn) {
  const map = { wired: 'Wired', '5G': 'Wi-Fi 5 GHz', '2.4G': 'Wi-Fi 2.4 GHz', iot_5G: 'IoT 5 GHz', iot_2G: 'IoT 2.4 GHz',
    'iot_2.4G': 'IoT 2.4 GHz', guest_5G: 'Guest 5 GHz', guest_2G: 'Guest 2.4 GHz', 'guest_2.4G': 'Guest 2.4 GHz' };
  return map[conn] || conn || '–';
}

function signalClass(dbm) {
  if (dbm === null || dbm === undefined) return '';
  if (dbm >= -60) return 'ok';
  if (dbm >= -72) return 'warn';
  return 'bad';
}

async function api(path, options = {}) {
  const response = await fetch(path, { credentials: 'same-origin', ...options });
  if (response.status === 401) { window.location = '/login'; throw new Error('signed out'); }
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
}

function post(path, body) {
  return api(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(body || {}) });
}

function card(label, value, sub, opts = {}) {
  const valueNode = el('div', { class: 'value' });
  if (opts.dot) valueNode.append(el('span', { class: `dot ${opts.dot}` }));
  valueNode.append(value);
  const node = el('div', { class: 'card' }, el('div', { class: 'label', text: label }), valueNode);
  if (sub) node.append(el('div', { class: 'sub', text: sub }));
  if (opts.ratio !== undefined && opts.ratio !== null) {
    const fill = el('span');
    fill.style.width = `${Math.min(100, Math.max(0, opts.ratio * 100))}%`;
    node.append(el('div', { class: 'bar' }, fill));
  }
  return node;
}

function renderHeader(data) {
  const r = data.router;
  const c = data.collector;
  const chip = document.getElementById('collector-state');
  const pauseBtn = document.getElementById('pause-btn');
  const banner = document.getElementById('banner');
  chip.replaceChildren();
  banner.hidden = true;
  banner.className = 'alert';

  if (c.paused) {
    chip.append(el('span', { class: 'dot warn' }), `Paused until ${when(c.paused_until)}`);
    pauseBtn.textContent = 'Resume';
    banner.className = 'alert warn';
    banner.textContent = 'Collection is paused and the router login is released, so you can use the router admin page. Usage during the pause is still counted when collection resumes.';
    banner.hidden = false;
  } else {
    pauseBtn.textContent = 'Pause 15 min';
    const ok = r && !c.last_error;
    chip.append(el('span', { class: `dot ${ok ? 'ok' : 'bad'}` }), ok ? `Updated ${new Date(r.taken_at * 1000).toLocaleTimeString()}` : 'Not collecting');
    if (c.last_error) {
      banner.textContent = `Collector: ${c.last_error}.${c.next_attempt ? ` Next attempt at ${new Date(c.next_attempt * 1000).toLocaleTimeString()}.` : ''}`;
      banner.hidden = false;
    }
  }

  if (r) {
    document.getElementById('router-title').textContent = r.model ? `TP-Link ${r.model}` : 'AX10 Dashboard';
    document.getElementById('router-sub').textContent = [r.hardware, r.firmware && `FW ${r.firmware}`].filter(Boolean).join(' · ');
  }
}

function renderCards(data) {
  const r = data.router;
  const online = data.devices.filter((d) => d.live);
  const down = online.reduce((s, d) => s + (d.down_bps || 0), 0);
  const up = online.reduce((s, d) => s + (d.up_bps || 0), 0);
  const today = data.devices.reduce((s, d) => s + (d.today_bytes || 0), 0);
  const cards = [];
  if (r) {
    const connected = r.internet_status === 'connected';
    cards.push(card('Internet', connected ? 'Connected' : (r.internet_status || 'Unknown'), `${(r.conn_type || '').toUpperCase()} · up ${duration(r.wan_uptime_seconds)}`, { dot: connected ? 'ok' : 'bad' }));
    cards.push(card('WAN IP', r.wan_ip || '–', r.wan_dns.length ? `DNS ${r.wan_dns.join(', ')}` : `Gateway ${r.wan_gateway || '–'}`));
    cards.push(card('CPU', r.cpu.all !== undefined ? `${Math.round(r.cpu.all * 100)}%` : '–',
      Object.entries(r.cpu).filter(([k]) => k !== 'all').map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(' · '), { ratio: r.cpu.all }));
    cards.push(card('Memory', r.mem_usage !== null ? `${Math.round(r.mem_usage * 100)}%` : '–', null, { ratio: r.mem_usage }));
    const bands = Object.entries(r.wifi).filter(([, on]) => on).map(([k]) => k.replace('_', ' ')).join(', ');
    cards.push(card('Wi-Fi on', bands || 'None', null));
  }
  cards.push(card('Clients online', String(online.length), `${data.devices.length} seen in ${data.retention_days} days`));
  const live = el('span', {}, el('span', { class: 'down', text: `↓ ${rate(down)}` }), '  ', el('span', { class: 'up', text: `↑ ${rate(up)}` }));
  cards.push(card('Live throughput', live, 'Sum of connected clients'));
  cards.push(card('Internet used today', bytes(today), 'All devices'));
  const local = online.filter((d) => d.local_transfer);
  cards.push(card('Local transfers now', String(local.length),
    local.length ? local.map((d) => d.name || d.mac).join(', ') : 'Device-to-device over Wi-Fi', { dot: local.length ? 'warn' : '' }));
  document.getElementById('cards').replaceChildren(...cards);
}

function sortValue(d, key) {
  const v = d[key];
  if (key === 'name') return (d.name || d.mac).toLowerCase();
  if (key === 'ip') return (d.ip || '').split('.').map((p) => p.padStart(3, '0')).join('.');
  if (key === 'connected_since') return d.live ? -(v || 0) : -Infinity;
  if (typeof v === 'string') return v.toLowerCase();
  return v ?? -Infinity;
}

function renderDevices(data) {
  const q = state.search.trim().toLowerCase();
  let rows = data.devices.filter((d) => state.filter === 'all' || d.live);
  if (q) rows = rows.filter((d) => [d.name, d.ip, d.device_type, ...d.macs.map((m) => m.mac)].some((v) => (v || '').toLowerCase().includes(q)));
  rows.sort((a, b) => {
    const x = sortValue(a, state.sort);
    const y = sortValue(b, state.sort);
    const cmp = x < y ? -1 : x > y ? 1 : 0;
    return state.asc ? cmp : -cmp;
  });

  const now = data.now;
  const body = rows.map((d) => {
    const name = el('div', { class: 'name' }, el('span', { class: `dot ${d.live ? 'ok' : ''}` }), d.name || d.mac);
    const conn = el('td', {}, connLabel(d.conn));
    if (d.live && d.signal_dbm !== null && d.signal_dbm !== undefined) {
      conn.append(el('div', { class: 'type' }, el('span', { class: `dot ${signalClass(d.signal_dbm)}` }), ` ${d.signal_dbm} dBm`,
        d.tx_rate_kbps ? ` · ${Math.round(d.tx_rate_kbps / 1000)} Mbps link` : ''));
    }
    const connected = d.live
      ? el('td', {}, duration(now - d.connected_since), el('div', { class: 'type', text: `since ${when(d.connected_since)}` }))
      : el('td', {}, 'Offline', el('div', { class: 'type', text: `last seen ${when(d.last_seen)}` }));
    const tr = el('tr', { class: d.live ? '' : 'offline', 'data-mac': d.mac, tabindex: '0' },
      el('td', {}, name, el('div', { class: 'type', text: d.device_type || '' })),
      conn,
      el('td', {}, d.ip || '–', el('div', { class: 'mac' }, d.mac,
        d.macs.length > 1 ? el('span', { class: 'badge', text: `${d.macs.length} MACs` }) : null,
        d.macs.length === 1 && d.macs[0].private ? el('span', { class: 'badge', text: 'private' }) : null)),
      el('td', { class: 'num down', text: d.live ? rate(d.down_bps) : '–' }),
      el('td', { class: 'num up', text: d.live ? rate(d.up_bps) : '–' }),
      el('td', { class: 'num' }, d.live && d.wifi_pps !== null && d.wifi_pps !== undefined ? `${Math.round(d.wifi_pps).toLocaleString()} pkt/s` : '–',
        d.local_transfer ? el('div', {}, el('span', { class: 'badge local', text: 'Local transfer' })) : null),
      connected,
      el('td', { class: 'num', text: d.live ? bytes(d.session_bytes) : '–' }),
      el('td', { class: 'num', text: bytes(d.today_bytes) }),
      el('td', { class: 'num', text: bytes(d.last7d_bytes) }),
      el('td', { class: 'num', text: bytes(d.last30d_bytes) }),
      el('td', { class: 'num', text: bytes(d.retained_bytes) }));
    tr.addEventListener('click', () => openDetail(d.mac));
    tr.addEventListener('keydown', (e) => { if (e.key === 'Enter') openDetail(d.mac); });
    return tr;
  });
  if (!body.length) body.push(el('tr', {}, el('td', { colspan: '12', class: 'muted', text: data.router ? 'No devices match.' : 'Waiting for router data…' })));
  document.querySelector('#devices tbody').replaceChildren(...body);

  document.querySelectorAll('#devices th[data-sort]').forEach((th) => {
    th.classList.toggle('sorted', th.dataset.sort === state.sort);
    th.classList.toggle('asc', th.dataset.sort === state.sort && state.asc);
  });
  document.getElementById('retained-head').textContent = `${data.retention_days} days`;
  document.getElementById('filter-all').textContent = `All seen (${data.retention_days} days)`;
}

function barChart(container, points, labelFn, axis) {
  const max = Math.max(1, ...points.map((p) => p.bytes));
  const cols = points.map((p) => {
    const col = el('div', { class: `col${p.bytes ? '' : ' zero'}`, title: `${labelFn(p)}: ${bytes(p.bytes)}` });
    if (p.bytes) col.style.height = `${Math.max(2, (p.bytes / max) * 100)}%`;
    return col;
  });
  const chart = el('div', { class: 'chart' }, ...cols);
  container.replaceChildren(chart, el('div', { class: 'chart-axis' }, el('span', { text: axis[0] }), el('span', { text: `peak ${bytes(max)}` }), el('span', { text: axis[1] })));
}

function stackChart(container, points, { labelEvery = 3 } = {}) {
  const max = Math.max(1, ...points.map((p) => p.down + p.up));
  const hourText = (p) => new Date(p.start * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const cols = points.map((p) => {
    const total = p.down + p.up;
    const title = `${new Date(p.start * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}\n↓ ${bytes(p.down)}  ↑ ${bytes(p.up)}`;
    const col = el('div', { class: `col${total ? '' : ' zero'}`, title });
    if (total) {
      col.style.height = `${Math.max(2, (total / max) * 100)}%`;
      const down = el('div', { class: 'seg-down' });
      const up = el('div', { class: 'seg-up' });
      down.style.flex = String(p.down);
      up.style.flex = String(p.up);
      col.append(down, up);
    }
    return col;
  });
  const labels = points.map((p, i) => el('span', { text: i % labelEvery === 0 ? hourText(p) : '' }));
  container.replaceChildren(
    el('div', { class: 'stack-chart' }, ...cols),
    el('div', { class: 'hour-axis' }, ...labels),
    el('div', { class: 'legend' },
      el('span', {}, el('span', { class: 'swatch down' }), 'Download'),
      el('span', {}, el('span', { class: 'swatch up' }), 'Upload'),
      el('span', { text: `Peak hour ${bytes(max)}` })));
}

function populateUsageSelect(devices) {
  const select = document.getElementById('usage-device');
  const sorted = [...devices].sort((a, b) => (a.name || a.mac).localeCompare(b.name || b.mac));
  const signature = sorted.map((d) => `${d.mac}|${d.name}|${d.ip}|${d.live}`).join(',');
  if (signature === state.usageSignature) return;
  state.usageSignature = signature;
  const options = [el('option', { value: '', text: 'All devices' })];
  for (const d of sorted) {
    options.push(el('option', { value: d.mac, text: `${d.name || d.mac} (${d.ip || d.mac})${d.live ? '' : ' · offline'}` }));
  }
  select.replaceChildren(...options);
  select.value = sorted.some((d) => d.mac === state.usageMac) ? state.usageMac : '';
  state.usageMac = select.value;
}

async function loadUsage() {
  const query = state.usageMac ? `?hours=24&mac=${encodeURIComponent(state.usageMac)}` : '?hours=24';
  const data = await api(`/api/usage${query}`);
  const total = (label, value, cls) => el('div', {}, el('div', { class: 'label', text: label }), el('div', { class: `value ${cls || ''}`, text: bytes(value) }));
  document.getElementById('usage-totals').replaceChildren(
    total('Downloaded', data.totals.down, 'down'),
    total('Uploaded', data.totals.up, 'up'),
    total('Total', data.totals.bytes));
  stackChart(document.getElementById('usage-chart'), data.points);
}

const LINK_REASONS = { hostname: 'Auto: same name', ip: 'Auto: same IP', manual: 'Manual' };

function detailError(message) {
  const node = document.getElementById('detail-error');
  node.textContent = message || '';
  node.hidden = !message;
}

async function detailAction(path, body, reopen) {
  try {
    const result = await post(path, body);
    await refresh();
    await openDetail(reopen(result));
  } catch (err) {
    detailError(`Could not update: ${err.message}`);
  }
}

function renderMacs(d) {
  const rows = d.macs.map((m) => el('tr', {},
    el('td', { class: 'mac' }, m.mac, m.private ? el('span', { class: 'badge', text: 'private' }) : null),
    el('td', { text: m.name || '–' }),
    el('td', { text: m.ip || '–' }),
    el('td', { text: m.online ? 'Online now' : when(m.last_seen) }),
    el('td', { class: 'num', text: bytes(m.total_bytes) }),
    el('td', { text: m.link_reason ? LINK_REASONS[m.link_reason] || m.link_reason : 'Primary' }),
    el('td', {}, m.link_reason ? (() => {
      const button = el('button', { type: 'button', class: 'secondary small', text: 'Unlink' });
      button.addEventListener('click', () => detailAction(`/api/devices/${encodeURIComponent(m.mac)}/unlink`, {}, () => d.mac));
      return button;
    })() : null)));
  document.querySelector('#macs tbody').replaceChildren(...rows);

  const others = (state.data ? state.data.devices : []).filter((o) => o.mac !== d.mac)
    .sort((a, b) => (a.name || a.mac).localeCompare(b.name || b.mac));
  const select = document.getElementById('merge-target');
  select.replaceChildren(el('option', { value: '', text: 'Choose a device…' }),
    ...others.map((o) => el('option', { value: o.mac, text: `${o.name || o.mac} (${o.ip || o.mac})${o.live ? '' : ' · offline'}` })));
  const button = document.getElementById('merge-btn');
  button.onclick = () => {
    if (!select.value) return;
    detailAction(`/api/devices/${encodeURIComponent(d.mac)}/link`, { target: select.value }, (result) => result.device);
  };
}

async function openDetail(mac) {
  const dialog = document.getElementById('detail');
  detailError('');
  const data = await api(`/api/devices/${encodeURIComponent(mac)}`);
  const d = data.device;
  renderMacs(d);
  document.getElementById('detail-title').textContent = d.name || d.mac;
  document.getElementById('detail-sub').textContent = `${d.macs.length > 1 ? `${d.macs.length} MACs` : d.mac} · ${d.ip || 'no IP'} · ${connLabel(d.conn)} · first seen ${when(d.first_seen)}`;

  stackChart(document.getElementById('hourly'), data.hourly, { labelEvery: 6 });
  barChart(document.getElementById('daily'), data.daily, (p) => p.date, [data.daily[0].date, 'today']);

  const rows = data.sessions.map((s) => el('tr', {},
    el('td', { text: when(s.started_at) }),
    el('td', { text: s.ended_at ? when(s.ended_at) : 'Still connected' }),
    el('td', { text: duration((s.ended_at || s.last_seen) - s.started_at) }),
    el('td', { class: 'num down', text: bytes(s.down_bytes) }),
    el('td', { class: 'num up', text: bytes(s.up_bytes) }),
    el('td', { class: 'num', text: bytes(s.bytes) }),
    el('td', { text: s.ip || '–' }),
    el('td', { text: connLabel(s.conn) })));
  if (!rows.length) rows.push(el('tr', {}, el('td', { colspan: '8', class: 'muted', text: 'No sessions recorded yet.' })));
  document.querySelector('#sessions tbody').replaceChildren(...rows);
  if (!dialog.open) dialog.showModal();
}

async function refresh() {
  try {
    const data = await api('/api/overview');
    state.data = data;
    renderHeader(data);
    renderCards(data);
    renderDevices(data);
    populateUsageSelect(data.devices);
    await loadUsage();
  } catch (err) {
    const banner = document.getElementById('banner');
    banner.className = 'alert';
    banner.textContent = `Could not load data: ${err.message}`;
    banner.hidden = false;
  }
}

document.querySelectorAll('#devices th[data-sort]').forEach((th) => th.addEventListener('click', () => {
  if (state.sort === th.dataset.sort) state.asc = !state.asc;
  else { state.sort = th.dataset.sort; state.asc = th.dataset.sort === 'name' || th.dataset.sort === 'ip'; }
  if (state.data) renderDevices(state.data);
}));
document.getElementById('search').addEventListener('input', (e) => { state.search = e.target.value; if (state.data) renderDevices(state.data); });
document.getElementById('filter').addEventListener('change', (e) => { state.filter = e.target.value; if (state.data) renderDevices(state.data); });
document.getElementById('usage-device').addEventListener('change', (e) => { state.usageMac = e.target.value; loadUsage(); });
document.getElementById('detail-close').addEventListener('click', () => document.getElementById('detail').close());
document.getElementById('pause-btn').addEventListener('click', async () => {
  const paused = state.data && state.data.collector.paused;
  await post(paused ? '/api/resume' : '/api/pause', paused ? {} : { minutes: 15 });
  refresh();
});

refresh();
setInterval(refresh, 10000);
