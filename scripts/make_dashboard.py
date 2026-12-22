#!/usr/bin/env python3
"""Generates grafana/dashboards/sysmon.json (kept as a script so the layout is easy to tweak)."""
import json
import os

DS = {"type": "prometheus", "uid": "prometheus"}
PCT_STEPS = [{"color": "green", "value": None}, {"color": "orange", "value": 70}, {"color": "red", "value": 85}]


def panel(pid, ptype, title, x, y, w, h, targets, unit=None, steps=None, vmin=None, vmax=None,
          mappings=None, options=None, transformations=None):
    defaults = {}
    if unit:
        defaults["unit"] = unit
    if vmin is not None:
        defaults["min"] = vmin
    if vmax is not None:
        defaults["max"] = vmax
    if steps:
        defaults["thresholds"] = {"mode": "absolute", "steps": steps}
    if mappings:
        defaults["mappings"] = mappings
    p = {
        "id": pid, "type": ptype, "title": title, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "targets": [dict({"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": legend}, **extra)
                    for i, (e, legend, extra) in enumerate(targets)],
    }
    if options:
        p["options"] = options
    if transformations:
        p["transformations"] = transformations
    return p


stat_opts = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
             "colorMode": "background", "graphMode": "area", "textMode": "auto"}

panels = [
    panel(1, "stat", "CPU %", 0, 0, 4, 4, [("sysmon_cpu_percent", "CPU", {})],
          unit="percent", steps=PCT_STEPS, vmin=0, vmax=100, options=stat_opts),
    panel(2, "stat", "Memory %", 4, 0, 4, 4, [("sysmon_memory_percent", "Memory", {})],
          unit="percent", steps=PCT_STEPS, vmin=0, vmax=100, options=stat_opts),
    panel(3, "stat", "Service status", 8, 0, 8, 4, [("sysmon_service_up", "{{service}}", {})],
          steps=[{"color": "red", "value": None}, {"color": "green", "value": 1}],
          mappings=[{"type": "value", "options": {"0": {"text": "DOWN", "color": "red", "index": 0},
                                                  "1": {"text": "UP", "color": "green", "index": 1}}}],
          options=dict(stat_opts, graphMode="none")),
    panel(4, "stat", "Firing alerts", 16, 0, 4, 4,
          [('count(ALERTS{alertstate="firing"}) or vector(0)', "alerts", {})],
          steps=[{"color": "green", "value": None}, {"color": "red", "value": 1}],
          options=dict(stat_opts, graphMode="none")),
    panel(5, "stat", "Processes", 20, 0, 4, 4, [("sysmon_process_count", "processes", {})],
          options=dict(stat_opts, colorMode="none")),
    panel(6, "timeseries", "CPU and memory %", 0, 4, 12, 8,
          [("sysmon_cpu_percent", "CPU %", {}), ("sysmon_memory_percent", "Memory %", {})],
          unit="percent", vmin=0, vmax=100),
    panel(7, "timeseries", "Disk used % (by filesystem)", 12, 4, 12, 8,
          [("sysmon_disk_used_percent", "{{path}}", {})], unit="percent", vmin=0, vmax=100),
    panel(8, "timeseries", "Network throughput", 0, 12, 12, 8,
          [("sum by (interface) (rate(sysmon_network_sent_bytes_total[1m]))", "{{interface}} sent", {}),
           ("sum by (interface) (rate(sysmon_network_received_bytes_total[1m]))", "{{interface}} received", {})],
          unit="Bps"),
    panel(9, "timeseries", "Top processes by CPU", 12, 12, 12, 8,
          [("sysmon_process_cpu_percent", "{{name}}", {})], unit="percent"),
    panel(10, "timeseries", "Log error lines per minute", 0, 20, 12, 8,
          [("increase(sysmon_log_errors_total[1m])", "{{file}}", {})]),
    panel(11, "table", "Active alerts", 12, 20, 12, 8,
          [('ALERTS{alertstate="firing"}', "", {"instant": True, "range": False, "format": "table"})],
          transformations=[{"id": "organize", "options": {
              "excludeByName": {"Time": True, "Value": True, "__name__": True, "alertstate": True,
                                "job": True, "instance": True}}}]),
]

dashboard = {
    "uid": "sysmon-overview",
    "title": "Linux Server Health & Reliability",
    "tags": ["sysmon"],
    "timezone": "browser",
    "schemaVersion": 39,
    "version": 1,
    "refresh": "5s",
    "time": {"from": "now-15m", "to": "now"},
    "panels": panels,
}

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "grafana", "dashboards", "sysmon.json")
os.makedirs(os.path.dirname(out), exist_ok=True)
with open(out, "w") as f:
    json.dump(dashboard, f, indent=2)
print("wrote", os.path.normpath(out))
