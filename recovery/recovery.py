#!/usr/bin/env python3
"""
Recovery + incident service.

Alertmanager POSTs alerts to /alert. For every alert this service:
  1. writes an incident record (timestamp, severity, target, status) to a CSV
  2. runs a *controlled* recovery action when one is configured for that alert

"Controlled" means:
  * only alerts listed in actions.json can trigger an action
  * only containers listed in the allow-list for that alert can be touched
  * a cool-down and an hourly cap stop restart loops
  * DRY_RUN=1 records what would happen without touching anything

Endpoints: POST /alert   GET /incidents   GET /healthz
"""
import csv
import http.client
import json
import logging
import os
import socket
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.getenv("PORT", "5001"))
INCIDENT_FILE = os.getenv("INCIDENT_FILE", "/data/incidents.csv")
ACTIONS_FILE = os.getenv("ACTIONS_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "actions.json"))
DRY_RUN = os.getenv("DRY_RUN", "0") == "1"
DOCKER_SOCK = os.getenv("DOCKER_SOCK", "/var/run/docker.sock")
FIELDS = ["timestamp", "incident_id", "event", "alertname", "severity", "target", "status", "detail"]

log = logging.getLogger("recovery")


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost")
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(30)
        self.sock.connect(self.unix_path)


def docker_restart(container):
    """Restart (or start, if stopped) a container through the Docker Engine API."""
    conn = UnixHTTPConnection(DOCKER_SOCK)
    try:
        conn.request("POST", f"/containers/{container}/restart?t=5")
        resp = conn.getresponse()
        body = resp.read()
    finally:
        conn.close()
    if resp.status != 204:
        raise RuntimeError(f"docker API returned {resp.status}: {body[:200]!r}")


class IncidentManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.open = {}        # alert key -> {"id", "start"}
        self.restarts = {}    # target -> [timestamps]
        self.counter = 0
        os.makedirs(os.path.dirname(os.path.abspath(INCIDENT_FILE)), exist_ok=True)
        if not os.path.exists(INCIDENT_FILE):
            with open(INCIDENT_FILE, "w", newline="") as f:
                csv.writer(f).writerow(FIELDS)
        with open(ACTIONS_FILE) as f:
            self.actions = json.load(f)

    def record(self, incident_id, event, alertname, severity, target, status, detail=""):
        row = [datetime.now().astimezone().isoformat(timespec="seconds"),
               incident_id, event, alertname, severity, target, status, detail]
        with open(INCIDENT_FILE, "a", newline="") as f:
            csv.writer(f).writerow(row)
        log.info("%s | %s | %s | %s | %s", incident_id, event, alertname, target, status)

    def handle(self, alert):
        labels = alert.get("labels", {})
        name = labels.get("alertname", "unknown")
        severity = labels.get("severity", "unknown")
        target = labels.get("service") or labels.get("path") or labels.get("instance") or "-"
        key = alert.get("fingerprint") or f"{name}/{target}"
        with self.lock:
            if alert.get("status") == "firing":
                self._firing(key, name, severity, target, labels, alert)
            elif alert.get("status") == "resolved":
                self._resolved(key, name, severity, target)

    def _firing(self, key, name, severity, target, labels, alert):
        inc = self.open.get(key)
        if inc is None:
            self.counter += 1
            inc = {"id": f"INC-{datetime.now():%Y%m%d-%H%M%S}-{self.counter:03d}", "start": time.time()}
            self.open[key] = inc
            summary = alert.get("annotations", {}).get("summary", "")
            self.record(inc["id"], "opened", name, severity, target, "open", summary)
        rule = self.actions.get(name)
        if rule is None:
            if inc.get("noted") is None:
                inc["noted"] = True
                self.record(inc["id"], "no_action", name, severity, target, "open",
                            "no automated recovery configured - manual investigation needed")
            return
        self._recover(inc, rule, name, severity, target, labels)

    def _recover(self, inc, rule, name, severity, target, labels):
        container = rule.get("targets", {}).get(labels.get(rule.get("label", "service"), ""))
        if container is None:
            self.record(inc["id"], "recovery_skipped", name, severity, target, "open",
                        "target not in allow-list")
            return
        now = time.time()
        history = [t for t in self.restarts.get(container, []) if now - t < 3600]
        self.restarts[container] = history
        if history and now - history[-1] < rule.get("cooldown_seconds", 60):
            return                                    # still cooling down; stay quiet
        if len(history) >= rule.get("max_restarts_per_hour", 3):
            if not inc.get("capped"):
                inc["capped"] = True
                self.record(inc["id"], "recovery_skipped", name, severity, target, "escalate",
                            f"restart cap reached for {container} - human intervention required")
            return
        history.append(now)
        try:
            if DRY_RUN:
                result, status = f"DRY_RUN: would restart container {container}", "recovering"
            else:
                docker_restart(container)
                result, status = f"restarted container {container}", "recovering"
        except Exception as exc:
            result, status = f"restart of {container} failed: {exc}", "recovery_failed"
        self.record(inc["id"], "recovery_attempted", name, severity, target, status, result)

    def _resolved(self, key, name, severity, target):
        inc = self.open.pop(key, None)
        if inc is None:
            self.record("-", "resolved", name, severity, target, "resolved", "no open incident tracked")
            return
        secs = int(time.time() - inc["start"])
        self.record(inc["id"], "resolved", name, severity, target, "resolved", f"time_to_recover_s={secs}")


class Handler(BaseHTTPRequestHandler):
    manager = None

    def _send(self, code, payload, ctype="application/json"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/alert":
            return self._send(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._send(400, {"error": "invalid JSON"})
        for alert in data.get("alerts", []):
            self.manager.handle(alert)
        self._send(200, {"ok": True})

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"ok": True, "dry_run": DRY_RUN})
        if self.path == "/incidents":
            with open(INCIDENT_FILE, newline="") as f:
                return self._send(200, list(csv.DictReader(f)))
        self._send(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    Handler.manager = IncidentManager()
    log.info("recovery service on :%d | dry_run=%s | incidents=%s", PORT, DRY_RUN, INCIDENT_FILE)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
