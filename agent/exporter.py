#!/usr/bin/env python3
"""
sysmon exporter - Linux server health metrics for Prometheus.

Exposes http://<host>:8000/metrics with:
  * CPU, memory, swap, load average
  * disk usage (per path) and free bytes (used for "disk will fill" prediction)
  * network bytes / errors / drops (per interface, counters)
  * top-N resource-heavy processes (aggregated by process name)
  * service health checks (http, tcp, process, systemd)
  * log error counters (lines matching LOG_PATTERN in LOG_FILES)

Configuration is via environment variables (defaults in brackets):
  EXPORTER_PORT [8000]   CHECK_INTERVAL [5]   TOP_N [5]
  DISK_PATHS    [/]                      comma separated
  SERVICES      []   e.g. "demo-web=http://localhost:8080,ssh=proc:sshd,db=tcp://localhost:5432,nginx=systemd:nginx"
  LOG_FILES     [/var/log/syslog]        comma separated
  LOG_PATTERN   [\\b(error|failed|failure|critical|panic|segfault|oom|out of memory)\\b]
"""
import logging
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import psutil
from prometheus_client import REGISTRY, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

log = logging.getLogger("sysmon")


def env_list(name, default=""):
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


PORT = int(os.getenv("EXPORTER_PORT", "8000"))
CHECK_INTERVAL = float(os.getenv("CHECK_INTERVAL", "5"))
TOP_N = int(os.getenv("TOP_N", "5"))
DISK_PATHS = env_list("DISK_PATHS", "/")
LOG_FILES = env_list("LOG_FILES", "/var/log/syslog")
LOG_PATTERN = re.compile(
    os.getenv("LOG_PATTERN", r"\b(error|failed|failure|critical|panic|segfault|oom|out of memory)\b"),
    re.IGNORECASE,
)
CHECK_TIMEOUT = 2.0
MAX_READ_BYTES = 8 * 1024 * 1024  # per log file per cycle


# --------------------------------------------------------------------------
# Service checks
# --------------------------------------------------------------------------
def parse_services(spec):
    """'name=target,name2=target2' -> {'name': 'target', ...}"""
    services = {}
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        name, sep, target = item.partition("=")
        if not sep or not name.strip() or not target.strip():
            log.warning("ignoring malformed SERVICES entry: %r", item)
            continue
        services[name.strip()] = target.strip()
    return services


def service_kind(target):
    for prefix, kind in (("http://", "http"), ("https://", "http"), ("tcp://", "tcp"),
                         ("proc:", "process"), ("systemd:", "systemd")):
        if target.startswith(prefix):
            return kind
    return None


def probe(kind, target):
    if kind == "http":
        with urllib.request.urlopen(target, timeout=CHECK_TIMEOUT) as resp:
            return 200 <= resp.status < 400
    if kind == "tcp":
        host, _, port = target[len("tcp://"):].rpartition(":")
        with socket.create_connection((host, int(port)), timeout=CHECK_TIMEOUT):
            return True
    if kind == "process":
        want = target[len("proc:"):]
        return any(p.info["name"] == want for p in psutil.process_iter(["name"]))
    if kind == "systemd":
        unit = target[len("systemd:"):]
        if not os.path.isdir("/run/systemd/system"):   # not booted with systemd -> state unknown
            raise FileNotFoundError("systemd is not running")
        return subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=CHECK_TIMEOUT,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    raise ValueError(kind)


def check_service(target):
    """Return (kind, up) where up is True/False, or None if it cannot be determined."""
    kind = service_kind(target)
    if kind is None:
        return "unknown", None
    try:
        return kind, probe(kind, target)
    except FileNotFoundError:      # e.g. systemctl not installed
        return kind, None
    except Exception:              # refused, timeout, HTTP 5xx ...
        return kind, False


# --------------------------------------------------------------------------
# Background checker: service health + log scanning
# (done off the scrape path so a slow check can never time out a scrape)
# --------------------------------------------------------------------------
class Checker(threading.Thread):
    def __init__(self, services, log_files):
        super().__init__(daemon=True)
        self.services = services
        self.lock = threading.Lock()
        self.service_state = {}                       # name -> (kind, up, seconds)
        self.log_counts = {f: 0 for f in log_files}   # file -> matching lines since start
        self.offsets = {}
        self.warned = set()
        for f in log_files:                           # ignore history; only count new lines
            try:
                self.offsets[f] = os.path.getsize(f)
            except OSError:
                pass
        self.pool = ThreadPoolExecutor(max_workers=max(1, len(services)))

    def check_services(self):
        def timed(item):
            name, target = item
            t0 = time.time()
            kind, up = check_service(target)
            return name, kind, up, time.time() - t0

        results = list(self.pool.map(timed, self.services.items()))
        with self.lock:
            for name, kind, up, secs in results:
                if up is None:
                    self.service_state.pop(name, None)
                    if name not in self.warned:
                        self.warned.add(name)
                        log.warning("cannot determine state of service %s (%s) - metric omitted", name, kind)
                else:
                    self.service_state[name] = (kind, up, secs)

    def scan_logs(self):
        for path in list(self.log_counts):
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            off = self.offsets.get(path, 0)
            if size < off:                            # truncated / rotated
                off = 0
            if size == off:
                self.offsets[path] = off
                continue
            try:
                with open(path, "rb") as fh:
                    fh.seek(off)
                    data = fh.read(MAX_READ_BYTES)
            except OSError as exc:
                log.warning("cannot read %s: %s", path, exc)
                continue
            self.offsets[path] = off + len(data)
            hits = sum(1 for line in data.decode("utf-8", "replace").splitlines()
                       if LOG_PATTERN.search(line))
            if hits:
                with self.lock:
                    self.log_counts[path] += hits

    def run_once(self):
        self.check_services()
        self.scan_logs()

    def run(self):
        while True:
            started = time.time()
            try:
                self.run_once()
            except Exception:
                log.exception("check cycle failed")
            time.sleep(max(0.5, CHECK_INTERVAL - (time.time() - started)))


# --------------------------------------------------------------------------
# Collector: system metrics are read at scrape time
# --------------------------------------------------------------------------
class SystemCollector:
    def __init__(self, checker):
        self.checker = checker
        psutil.cpu_percent(interval=None)                       # prime the counters
        for _ in psutil.process_iter(["cpu_percent"]):
            pass

    def collect(self):
        g = GaugeMetricFamily("sysmon_cpu_percent", "Overall CPU utilisation (%)")
        g.add_metric([], psutil.cpu_percent(interval=None))
        yield g

        g = GaugeMetricFamily("sysmon_cpu_core_percent", "Per-core CPU utilisation (%)", labels=["core"])
        for i, v in enumerate(psutil.cpu_percent(interval=None, percpu=True)):
            g.add_metric([str(i)], v)
        yield g

        g = GaugeMetricFamily("sysmon_load1", "1-minute load average")
        g.add_metric([], os.getloadavg()[0])
        yield g

        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        g = GaugeMetricFamily("sysmon_memory_percent", "Memory in use (%), excludes reclaimable cache")
        g.add_metric([], 100.0 * (vm.total - vm.available) / vm.total)
        yield g
        g = GaugeMetricFamily("sysmon_memory_available_bytes", "Memory available (bytes)")
        g.add_metric([], vm.available)
        yield g
        g = GaugeMetricFamily("sysmon_swap_percent", "Swap in use (%)")
        g.add_metric([], sw.percent)
        yield g

        used = GaugeMetricFamily("sysmon_disk_used_percent", "Filesystem used (%)", labels=["path"])
        free = GaugeMetricFamily("sysmon_disk_free_bytes", "Filesystem free space (bytes)", labels=["path"])
        for path in DISK_PATHS:
            try:
                du = psutil.disk_usage(path)
            except OSError:
                continue
            used.add_metric([path], du.percent)
            free.add_metric([path], du.free)
        yield used
        yield free

        sent = CounterMetricFamily("sysmon_network_sent_bytes", "Bytes sent", labels=["interface"])
        recv = CounterMetricFamily("sysmon_network_received_bytes", "Bytes received", labels=["interface"])
        errs = CounterMetricFamily("sysmon_network_errors", "Interface errors (in+out)", labels=["interface"])
        drops = CounterMetricFamily("sysmon_network_drops", "Dropped packets (in+out)", labels=["interface"])
        for nic, c in psutil.net_io_counters(pernic=True).items():
            if nic == "lo":
                continue
            sent.add_metric([nic], c.bytes_sent)
            recv.add_metric([nic], c.bytes_recv)
            errs.add_metric([nic], c.errin + c.errout)
            drops.add_metric([nic], c.dropin + c.dropout)
        yield from (sent, recv, errs, drops)

        cpu_by_name, mem_by_name, count = {}, {}, 0
        for p in psutil.process_iter(["name", "cpu_percent", "memory_info"]):
            info = p.info
            name = info["name"] or "unknown"
            cpu_by_name[name] = cpu_by_name.get(name, 0.0) + (info["cpu_percent"] or 0.0)
            if info["memory_info"]:
                mem_by_name[name] = mem_by_name.get(name, 0) + info["memory_info"].rss
            count += 1
        g = GaugeMetricFamily("sysmon_process_count", "Number of running processes")
        g.add_metric([], count)
        yield g
        g = GaugeMetricFamily("sysmon_process_cpu_percent",
                              "CPU % of the top processes by name (100 = one core)", labels=["name"])
        for name, v in sorted(cpu_by_name.items(), key=lambda kv: kv[1], reverse=True)[:TOP_N]:
            g.add_metric([name], v)
        yield g
        g = GaugeMetricFamily("sysmon_process_memory_bytes",
                              "Resident memory of the top processes by name", labels=["name"])
        for name, v in sorted(mem_by_name.items(), key=lambda kv: kv[1], reverse=True)[:TOP_N]:
            g.add_metric([name], v)
        yield g

        with self.checker.lock:
            states = dict(self.checker.service_state)
            counts = dict(self.checker.log_counts)
        up = GaugeMetricFamily("sysmon_service_up", "1 if the service check passes, else 0",
                               labels=["service", "type"])
        rt = GaugeMetricFamily("sysmon_service_check_seconds", "Duration of the last check",
                               labels=["service"])
        for name, (kind, is_up, secs) in states.items():
            up.add_metric([name, kind], 1 if is_up else 0)
            rt.add_metric([name], secs)
        yield up
        yield rt

        c = CounterMetricFamily("sysmon_log_errors", "Log lines matching the error pattern", labels=["file"])
        for path, n in counts.items():
            c.add_metric([path], n)
        yield c


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    services = parse_services(os.getenv("SERVICES", ""))
    checker = Checker(services, LOG_FILES)
    checker.run_once()
    checker.start()
    REGISTRY.register(SystemCollector(checker))
    start_http_server(PORT)
    log.info("exporter listening on :%d | services=%s | disks=%s | logs=%s",
             PORT, list(services) or "-", DISK_PATHS, LOG_FILES)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        log.info("stopped")


if __name__ == "__main__":
    main()
