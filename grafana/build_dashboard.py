import json
import sys

DS = {'type': 'prometheus', 'uid': 'ax10-prometheus'}
MAC = 'device=~"$device"'
panels = []
pid = 0


def nid():
    global pid
    pid += 1
    return pid


BARS = 100


def target(expr, legend='', ref='A', instant=False, fmt=None, interval=None):
    t = {'datasource': DS, 'expr': expr, 'legendFormat': legend, 'refId': ref, 'range': not instant,
         'instant': instant}
    if fmt:
        t['format'] = fmt
    if interval:
        t['interval'] = interval
    return t


def row(title, y):
    panels.append({'type': 'row', 'title': title, 'id': nid(), 'collapsed': False,
                   'gridPos': {'h': 1, 'w': 24, 'x': 0, 'y': y}, 'panels': []})


def stat(title, expr, x, y, w=3, unit='none', mappings=None, thresholds=None, decimals=None, desc='', h=4,
         color=None):
    defaults = {'unit': unit, 'mappings': mappings or [], 'color': {'mode': 'thresholds'},
                'thresholds': {'mode': 'absolute', 'steps': thresholds or [{'color': color or 'blue', 'value': None}]}}
    if decimals is not None:
        defaults['decimals'] = decimals
    panels.append({
        'type': 'stat', 'title': title, 'id': nid(), 'datasource': DS, 'description': desc,
        'gridPos': {'h': h, 'w': w, 'x': x, 'y': y},
        'targets': [target(expr, instant=True)],
        'fieldConfig': {'defaults': defaults, 'overrides': []},
        'options': {'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False},
                    'colorMode': 'value', 'graphMode': 'none', 'textMode': 'value', 'justifyMode': 'center'},
    })


def timeseries(title, targets, x, y, w=12, h=8, unit='none', draw='line', stack=False, desc='', extra=None,
               interval=None):
    custom = {'drawStyle': draw, 'lineWidth': 1, 'fillOpacity': 80 if draw == 'bars' else 12,
              'showPoints': 'never', 'spanNulls': False, 'axisSoftMin': 0 if unit != 'dBm' else None,
              'stacking': {'mode': 'normal' if stack else 'none', 'group': 'A'}}
    if unit == 'dBm':
        custom.pop('axisSoftMin')
    panel = {
        'type': 'timeseries', 'title': title, 'id': nid(), 'datasource': DS, 'description': desc,
        'gridPos': {'h': h, 'w': w, 'x': x, 'y': y}, 'targets': targets,
        'fieldConfig': {'defaults': {'unit': unit, 'custom': custom, 'color': {'mode': 'palette-classic'}},
                        'overrides': []},
        'options': {'legend': {'displayMode': 'table', 'placement': 'right', 'calcs': extra or ['lastNotNull']},
                    'tooltip': {'mode': 'multi', 'sort': 'desc'}},
    }
    if interval:
        panel['interval'] = interval
    if draw == 'bars':
        panel['maxDataPoints'] = BARS
    panels.append(panel)


y = 0
row('Router', y)
y += 1
stat('Internet', 'max(tplink_router_internet_connected)', 0, y, mappings=[
    {'type': 'value', 'options': {'0': {'text': 'Down', 'color': 'red'}, '1': {'text': 'Connected', 'color': 'green'}}}],
     thresholds=[{'color': 'red', 'value': None}, {'color': 'green', 'value': 1}])
stat('Collector', 'max(tplink_router_up)', 3, y, mappings=[
    {'type': 'value', 'options': {'0': {'text': 'Not polling', 'color': 'red'}, '1': {'text': 'Polling', 'color': 'green'}}}],
     thresholds=[{'color': 'red', 'value': None}, {'color': 'green', 'value': 1}],
     desc='0 when paused from the local UI, logged out by a browser session, or the router is unreachable.')
stat('WAN uptime', 'max(tplink_router_wan_uptime_seconds)', 6, y, unit='s')
stat('Clients online', 'sum(tplink_client_online)', 9, y)
stat('CPU', 'max(tplink_router_cpu_usage_ratio{cpu="all"})', 12, y, unit='percentunit',
     thresholds=[{'color': 'green', 'value': None}, {'color': 'orange', 'value': 0.7}, {'color': 'red', 'value': 0.9}])
stat('Memory', 'max(tplink_router_memory_usage_ratio)', 15, y, unit='percentunit',
     thresholds=[{'color': 'green', 'value': None}, {'color': 'orange', 'value': 0.8}, {'color': 'red', 'value': 0.9}])
stat('Live download', 'sum(tplink_client_download_bytes_per_second) * 8', 18, y, unit='bps')
stat('Live upload', 'sum(tplink_client_upload_bytes_per_second) * 8', 21, y, unit='bps')
y += 4

DOWN = f'tplink_client_download_bytes_total{{{MAC}}}'
UP = f'tplink_client_upload_bytes_total{{{MAC}}}'
SPLIT_NOTE = ('Internet traffic only: the router counter excludes local device-to-device transfers. Totals are measured by the router. The download/upload split is estimated from the live rates the '
              'router reports at each poll. Use the Device picker at the top to select devices.')


def fixed_color(name, color):
    return {'matcher': {'id': 'byName', 'options': name},
            'properties': [{'id': 'color', 'value': {'mode': 'fixed', 'fixedColor': color}}]}


def down_up_panel(title, x, y, w, h, legend_down='Download', legend_up='Upload', **extra):
    panel = {
        'type': 'timeseries', 'title': title, 'id': nid(), 'datasource': DS, 'description': SPLIT_NOTE + HOUR_NOTE,
        'gridPos': {'h': h, 'w': w, 'x': x, 'y': y}, 'interval': '1m', 'maxDataPoints': BARS,
        'targets': [target(f'sum(increase({DOWN}[$__interval]))', legend_down, ref='A'),
                    target(f'sum(increase({UP}[$__interval]))', legend_up, ref='B')],
        'fieldConfig': {
            'defaults': {'unit': 'decbytes', 'min': None, 'color': {'mode': 'palette-classic'},
                         'custom': {'drawStyle': 'line', 'lineInterpolation': 'smooth', 'lineWidth': 2,
                                    'fillOpacity': 25, 'gradientMode': 'opacity', 'showPoints': 'never',
                                    'spanNulls': False, 'stacking': {'mode': 'none', 'group': 'A'}}},
            'overrides': [fixed_color(legend_down, 'blue'), fixed_color(legend_up, 'orange'),
                          {'matcher': {'id': 'byName', 'options': legend_up},
                           'properties': [{'id': 'custom.transform', 'value': 'negative-Y'}]}]},
        'options': {'legend': {'displayMode': 'table', 'placement': 'bottom', 'calcs': ['sum', 'max']},
                    'tooltip': {'mode': 'multi', 'sort': 'none'}},
    }
    panel.update(extra)
    panels.append(panel)


HOUR_NOTE = (' Follows the time picker. Each point is the data used in one interval, and the interval scales with the range (about 1 minute per point for 30 '
             'minutes, about 15 minutes for 24 hours). Legend Total is the sum for the selected range.')
row('Internet download and upload (selected time range)', y)
y += 1
down_up_panel('Download (up) and upload (down)', 0, y, 16, 11)
stat('Internet downloaded', f'sum(increase({DOWN}[$__range]))', 16, y, w=4, unit='decbytes', color='blue', desc=SPLIT_NOTE)
stat('Internet uploaded', f'sum(increase({UP}[$__range]))', 20, y, w=4, unit='decbytes', color='orange', desc=SPLIT_NOTE)
panels.append({
    'type': 'table', 'title': 'Internet usage per device (selected range)', 'id': nid(), 'datasource': DS, 'description': SPLIT_NOTE,
    'gridPos': {'h': 7, 'w': 8, 'x': 16, 'y': y + 4},
    'targets': [target(f'sum by (device, name) (increase({DOWN}[$__range]))', ref='A', instant=True, fmt='table'),
                target(f'sum by (device, name) (increase({UP}[$__range]))', ref='B', instant=True, fmt='table')],
    'transformations': [
        {'id': 'merge', 'options': {}},
        {'id': 'calculateField', 'options': {'mode': 'binary', 'alias': 'Total', 'binary': {
            'left': {'matcher': {'id': 'byName', 'options': 'Value #A'}}, 'operator': '+',
            'right': {'matcher': {'id': 'byName', 'options': 'Value #B'}}}}},
        {'id': 'organize', 'options': {
            'excludeByName': {'Time': True, 'device': True},
            'indexByName': {'name': 0, 'Value #A': 1, 'Value #B': 2, 'Total': 3},
            'renameByName': {'name': 'Device', 'Value #A': 'Download', 'Value #B': 'Upload'}}},
        {'id': 'sortBy', 'options': {'sort': [{'field': 'Total', 'desc': True}]}},
    ],
    'fieldConfig': {'defaults': {'unit': 'decbytes', 'custom': {'align': 'auto'}}, 'overrides': [
        {'matcher': {'id': 'byName', 'options': 'Device'}, 'properties': [{'id': 'unit', 'value': 'string'}]},
        {'matcher': {'id': 'byName', 'options': 'Download'}, 'properties': [
            {'id': 'color', 'value': {'mode': 'fixed', 'fixedColor': 'blue'}},
            {'id': 'custom.cellOptions', 'value': {'type': 'color-text'}}]},
        {'matcher': {'id': 'byName', 'options': 'Upload'}, 'properties': [
            {'id': 'color', 'value': {'mode': 'fixed', 'fixedColor': 'orange'}},
            {'id': 'custom.cellOptions', 'value': {'type': 'color-text'}}]}]},
    'options': {'showHeader': True, 'cellHeight': 'sm', 'footer': {'show': False}},
})
y += 11
down_up_panel('${device:text}', 0, y, 8, 7, repeat='device', repeatDirection='h', maxPerRow=3)
y += 7

row('Internet usage per device', y)
y += 1
panels.append({
    'type': 'bargauge', 'title': 'Internet data used in selected time range', 'id': nid(), 'datasource': DS,
    'description': 'Download + upload combined, from the router per-device counter. Internet traffic only.',
    'gridPos': {'h': 10, 'w': 8, 'x': 0, 'y': y},
    'targets': [target(f'sort_desc(sum by (device, name) (increase(tplink_client_traffic_bytes_total{{{MAC}}}[$__range])))',
                       '{{name}}', instant=True)],
    'fieldConfig': {'defaults': {'unit': 'decbytes', 'min': 0, 'color': {'mode': 'continuous-BlPu'},
                                 'thresholds': {'mode': 'absolute', 'steps': [{'color': 'blue', 'value': None}]}},
                    'overrides': []},
    'options': {'orientation': 'horizontal', 'displayMode': 'gradient', 'showUnfilled': True, 'valueMode': 'color',
                'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False}, 'namePlacement': 'top'},
})
timeseries('Internet usage per device over time',
           [target(f'sum by (device, name) (increase(tplink_client_traffic_bytes_total{{{MAC}}}[$__interval]))',
                   '{{name}}')],
           8, y, w=16, h=10, unit='decbytes', draw='bars', stack=True, extra=['sum', 'max'], interval='1m',
           desc='Follows the time picker; bar width scales with the range. Legend Total is the sum for the selected range.')
y += 10
timeseries('Daily internet usage per device (UTC days)',
           [target(f'sum by (device, name) (increase(tplink_client_traffic_bytes_total{{{MAC}}}[1d]))', '{{name}}',
                   interval='1d')],
           0, y, w=24, h=9, unit='decbytes', draw='bars', stack=True, extra=['sum', 'mean'], interval='1d',
           desc='One bar per completed UTC day (ends 05:30 IST). A day appears once it is complete, so this panel '
                'is empty on the first day. Pick a range of 7 days or more. The local UI shows exact IST days '
                'including today.')
y += 9

row('Devices', y)
y += 1
table_targets = [
    target(f'max by (mac, device, name, ip, conn, device_type, guest) (tplink_client_info{{{MAC}}})', ref='A',
           instant=True, fmt='table'),
    target(f'max by (mac, device, name) (tplink_client_download_bytes_per_second{{{MAC}}}) * 8', ref='B',
           instant=True, fmt='table'),
    target(f'max by (mac, device, name) (tplink_client_upload_bytes_per_second{{{MAC}}}) * 8', ref='C',
           instant=True, fmt='table'),
    target(f'max by (mac, device, name) (tplink_client_signal_dbm{{{MAC}}})', ref='D', instant=True, fmt='table'),
    target(f'max by (mac, device, name) (tplink_client_link_tx_bits_per_second{{{MAC}}})', ref='E', instant=True,
           fmt='table'),
    target(f'max by (mac, device, name) (tplink_client_connected_seconds{{{MAC}}})', ref='F', instant=True,
           fmt='table'),
    target(f'sum by (mac, device, name) (increase(tplink_client_traffic_bytes_total{{{MAC}}}[$__range]))', ref='G',
           instant=True, fmt='table'),
]


def override(name, unit, display=None, extra=None):
    props = [{'id': 'unit', 'value': unit}]
    if display:
        props.append({'id': 'displayName', 'value': display})
    props += extra or []
    return {'matcher': {'id': 'byName', 'options': name}, 'properties': props}


panels.append({
    'type': 'table', 'title': 'Connected devices', 'id': nid(), 'datasource': DS,
    'gridPos': {'h': 10, 'w': 24, 'x': 0, 'y': y}, 'targets': table_targets,
    'transformations': [
        {'id': 'merge', 'options': {}},
        {'id': 'filterByValue', 'options': {'type': 'include', 'match': 'any', 'filters': [
            {'fieldName': 'Value #A', 'config': {'id': 'equal', 'options': {'value': 1}}}]}},
        {'id': 'organize', 'options': {
            'excludeByName': {'Time': True, '__name__': True, 'instance': True, 'job': True, 'Value #A': True,
                              'device': True},
            'indexByName': {'name': 0, 'device_type': 1, 'conn': 2, 'ip': 3, 'mac': 4, 'Value #B': 5, 'Value #C': 6,
                            'Value #D': 7, 'Value #E': 8, 'Value #F': 9, 'Value #G': 10, 'guest': 11},
            'renameByName': {'name': 'Device', 'device_type': 'Type', 'conn': 'Connection', 'ip': 'IP', 'mac': 'MAC',
                             'guest': 'Guest', 'Value #B': 'Download', 'Value #C': 'Upload', 'Value #D': 'Signal',
                             'Value #E': 'Link rate', 'Value #F': 'Connected for', 'Value #G': 'Used (range)'}}},
        {'id': 'sortBy', 'options': {'sort': [{'field': 'Used (range)', 'desc': True}]}},
    ],
    'fieldConfig': {'defaults': {'custom': {'align': 'auto', 'filterable': True}}, 'overrides': [
        override('Download', 'bps'), override('Upload', 'bps'),
        override('Signal', 'dBm', extra=[
            {'id': 'thresholds', 'value': {'mode': 'absolute', 'steps': [
                {'color': 'red', 'value': None}, {'color': 'orange', 'value': -72}, {'color': 'green', 'value': -60}]}},
            {'id': 'custom.cellOptions', 'value': {'type': 'color-text'}}]),
        override('Link rate', 'bps'), override('Connected for', 's'),
        override('Used (range)', 'decbytes', extra=[
            {'id': 'custom.cellOptions', 'value': {'type': 'gauge', 'mode': 'gradient'}},
            {'id': 'color', 'value': {'mode': 'continuous-BlPu'}}]),
    ]},
    'options': {'showHeader': True, 'cellHeight': 'sm', 'footer': {'show': False}},
})
y += 10

panels.append({
    'type': 'state-timeline', 'title': 'Connected / disconnected', 'id': nid(), 'datasource': DS,
    'gridPos': {'h': 9, 'w': 24, 'x': 0, 'y': y},
    'targets': [target(f'max by (device, name) (tplink_client_online{{{MAC}}})', '{{name}}')],
    'fieldConfig': {'defaults': {
        'color': {'mode': 'thresholds'},
        'thresholds': {'mode': 'absolute', 'steps': [{'color': 'transparent', 'value': None},
                                                      {'color': 'green', 'value': 1}]},
        'mappings': [{'type': 'value', 'options': {'0': {'text': 'Offline', 'color': 'transparent'},
                                                   '1': {'text': 'Online', 'color': 'green'}}}],
        'custom': {'fillOpacity': 75, 'lineWidth': 0}}, 'overrides': []},
    'options': {'showValue': 'never', 'mergeValues': True, 'rowHeight': 0.8, 'alignValue': 'left',
                'legend': {'showLegend': False}, 'tooltip': {'mode': 'single'}},
    'description': 'Gaps mean the collector was not polling (paused or logged out), not that the device was offline.',
})
y += 9

row('Live traffic and Wi-Fi', y)
y += 1
timeseries('Download rate per device', [target(f'sum by (device, name) (tplink_client_download_bytes_per_second{{{MAC}}}) * 8', '{{name}}')],
           0, y, unit='bps', extra=['mean', 'max'])
timeseries('Upload rate per device', [target(f'sum by (device, name) (tplink_client_upload_bytes_per_second{{{MAC}}}) * 8', '{{name}}')],
           12, y, unit='bps', extra=['mean', 'max'])
y += 8
timeseries('Wi-Fi signal', [target(f'max by (device, name) (tplink_client_signal_dbm{{{MAC}}})', '{{name}}')], 0, y, unit='dBm',
           extra=['lastNotNull', 'min'], desc='Above -60 dBm is good, below -72 dBm is weak.')
timeseries('Wi-Fi link rate (router to device)', [target(f'max by (device, name) (tplink_client_link_tx_bits_per_second{{{MAC}}})', '{{name}}')],
           12, y, unit='bps', extra=['lastNotNull', 'min'])
y += 8

LOCAL_NOTE = ('Router Wi-Fi packet counters (rxpkts + txpkts). Unlike the usage counter these include '
              'device-to-device transfers on the LAN. Packets, not bytes: bulk transfers are about 1.4 KB per packet.')
row('Local Wi-Fi activity (includes device-to-device transfers)', y)
y += 1
timeseries('Wi-Fi packets per second per device',
           [target(f'sum by (device, name) (rate(tplink_client_wifi_rx_packets_total{{{MAC}}}[2m])) + '
                   f'sum by (device, name) (rate(tplink_client_wifi_tx_packets_total{{{MAC}}}[2m]))', '{{name}}')],
           0, y, w=16, unit='pps', extra=['mean', 'max'], desc=LOCAL_NOTE)
stat('Devices in a local transfer now', f'sum(max by (device) (tplink_client_local_transfer_likely{{{MAC}}})) or vector(0)',
     16, y, w=8, h=8, thresholds=[{'color': 'green', 'value': None}, {'color': 'orange', 'value': 1}],
     desc='Many Wi-Fi packets with almost no internet traffic: probably a copy, cast or backup between your own devices.')
y += 8
panels.append({
    'type': 'state-timeline', 'title': 'Likely local transfers', 'id': nid(), 'datasource': DS, 'description': LOCAL_NOTE,
    'gridPos': {'h': 7, 'w': 24, 'x': 0, 'y': y},
    'targets': [target(f'max by (device, name) (tplink_client_local_transfer_likely{{{MAC}}})', '{{name}}')],
    'fieldConfig': {'defaults': {
        'color': {'mode': 'thresholds'},
        'thresholds': {'mode': 'absolute', 'steps': [{'color': 'transparent', 'value': None},
                                                      {'color': 'orange', 'value': 1}]},
        'mappings': [{'type': 'value', 'options': {'0': {'text': 'No', 'color': 'transparent'},
                                                   '1': {'text': 'Local transfer', 'color': 'orange'}}}],
        'custom': {'fillOpacity': 80, 'lineWidth': 0}}, 'overrides': []},
    'options': {'showValue': 'never', 'mergeValues': True, 'rowHeight': 0.8, 'alignValue': 'left',
                'legend': {'showLegend': False}, 'tooltip': {'mode': 'single'}},
})
y += 7

row('Router health', y)
y += 1
timeseries('CPU', [target('tplink_router_cpu_usage_ratio', '{{cpu}}')], 0, y, w=8, unit='percentunit',
           extra=['mean', 'max'])
timeseries('Memory', [target('tplink_router_memory_usage_ratio', 'memory')], 8, y, w=8, unit='percentunit',
           extra=['mean', 'max'])
timeseries('Clients by connection', [target('tplink_router_clients', '{{conn}}')], 16, y, w=8, stack=True,
           extra=['lastNotNull', 'max'])
y += 8
timeseries('WAN uptime', [target('tplink_router_wan_uptime_seconds', 'uptime')], 0, y, w=8, unit='s',
           desc='Drops to zero show PPPoE reconnects.')
timeseries('Collector poll duration', [target('tplink_collector_poll_duration_seconds', 'duration'),
                                       target('increase(tplink_collector_poll_errors_total[5m])', 'errors / 5m', ref='B')],
           8, y, w=8, unit='s')
panels.append({
    'type': 'table', 'title': 'Router details', 'id': nid(), 'datasource': DS,
    'gridPos': {'h': 8, 'w': 8, 'x': 16, 'y': y},
    'targets': [target('tplink_router_info', instant=True, fmt='table')],
    'transformations': [
        {'id': 'organize', 'options': {'excludeByName': {'Time': True, '__name__': True, 'instance': True, 'job': True,
                                                         'Value': True}}},
        {'id': 'reduce', 'options': {'reducers': ['lastNotNull'], 'mode': 'seriesToRows'}},
    ],
    'fieldConfig': {'defaults': {}, 'overrides': []},
    'options': {'showHeader': False, 'cellHeight': 'sm'},
})

dashboard = {
    'uid': 'ax10-network', 'title': 'TP-Link Archer AX10', 'tags': ['tplink', 'network'],
    'timezone': '', 'editable': False, 'graphTooltip': 1, 'refresh': '30s', 'schemaVersion': 39,
    'time': {'from': 'now-24h', 'to': 'now'},
    'timepicker': {'refresh_intervals': ['15s', '30s', '1m', '5m', '15m']},
    'templating': {'list': [{
        'name': 'device', 'label': 'Device', 'type': 'query', 'datasource': DS,
        'description': 'One entry per physical device. MACs linked in the local UI are grouped together.',
        'query': {'query': 'query_result(max by (device, name) (tplink_client_traffic_bytes_total))',
                  'refId': 'device'},
        'definition': 'query_result(max by (device, name) (tplink_client_traffic_bytes_total))',
        'regex': '/device="(?<value>[^"]+)",name="(?<text>[^"]+)"/',
        'multi': True, 'includeAll': True, 'allValue': '.*', 'refresh': 2, 'sort': 5,
        'current': {'selected': True, 'text': ['All'], 'value': ['$__all']},
    }]},
    'annotations': {'list': []},
    'panels': panels,
}
json.dump(dashboard, sys.stdout, indent=2)
sys.stdout.write('\n')
