# Linux Server Reliability & Monitoring System

A monitoring stack that watches a Linux server, alerts on resource exhaustion and service
failures, runs **controlled** automated recovery, and keeps an incident log.

**Tech:** Python (psutil, prometheus-client) · Linux · Prometheus · Alertmanager · Grafana · Docker · Bash

## Architecture

```
 Linux host (WSL2 / Ubuntu)
 ┌───────────────────────────────────────────────┐
 │ Python agent (agent/exporter.py)  :8000       │
 │  CPU · RAM · disk · network · processes       │
 │  service checks · log error counters          │
 └──────────────┬────────────────────────────────┘
                │ scrape every 5s
 Docker Compose │
 ┌──────────────▼───────────┐  alerts   ┌──────────────────┐  webhook  ┌───────────────────────┐
 │ Prometheus  :9090        │──────────▶│ Alertmanager     │──────────▶│ Recovery service      │
 │ storage + alert rules    │           │ :9093            │           │ :5001                 │
 └──────────────┬───────────┘           └──────────────────┘           │ - incident log (CSV)  │
                │ query                                                │ - allow-listed restart│
 ┌──────────────▼───────────┐                                          └──────────┬────────────┘
 │ Grafana  :3000           │            ┌──────────────────┐   restart via        │
 │ dashboard                │            │ demo-web (nginx) │◀──Docker socket──────┘
 └──────────────────────────┘            │ :8080 test svc   │
                                         └──────────────────┘
```

## Features

| Feature | Where |
|---|---|
| CPU, memory, swap, load, disk, network metrics | `agent/exporter.py` |
| Top resource-heavy processes (by name) | `sysmon_process_*` metrics |
| Service checks: `http`, `tcp`, `proc`ess, `systemd` | `SERVICES` env var |
| Log monitoring (regex match on new log lines) | `LOG_FILES`, `LOG_PATTERN` |
| Threshold alerts + disk-fill prediction | `prometheus/alert_rules.yml` |
| Historical metrics (15 days) | Prometheus |
| Dashboard | `grafana/dashboards/sysmon.json` |
| Automated, allow-listed recovery with cool-down and hourly cap | `recovery/` |
| Incident log: timestamp, severity, target, status, time-to-recover | `data/incidents.csv` |
| Failure simulators | `scripts/simulate_*.sh` |

## Setup (Ubuntu on WSL2)

Prerequisites: Docker Desktop with **Settings → Resources → WSL integration → Ubuntu** enabled.
Check with `docker --version` and `docker compose version` inside Ubuntu.

```bash
# 1. get the project into your Linux home folder
cd ~ && unzip /mnt/c/Users/<YourWindowsUser>/Downloads/sysmon-reliability.zip && cd sysmon-reliability
chmod +x scripts/*.sh

# 2. Python environment for the agent
sudo apt install -y python3 python3-venv python3-pip
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# 3. start Prometheus, Alertmanager, Grafana, recovery service and the demo web server
docker compose up -d --build
docker compose ps

# 4. start the agent (leave this terminal open)
./scripts/run_agent.sh
```

Verify (open a second terminal):

```bash
curl -s localhost:8000/metrics | grep -E "sysmon_(cpu|memory)_percent|sysmon_service_up"
curl -s localhost:8080 | head -3           # demo-web answers
```

Then in your browser:
- Prometheus targets: http://localhost:9090/targets (job `sysmon-agent` must be **UP**)
- Alerts: http://localhost:9090/alerts
- Grafana: http://localhost:3000 (admin / admin), dashboard "Linux Server Health & Reliability"
- Alertmanager: http://localhost:9093

## Failure scenarios (run each from a second terminal, with the agent running)

| # | Scenario | Command | Expected |
|---|---|---|---|
| 1 | High CPU | `./scripts/simulate_cpu.sh 90` | `HighCPU` fires after about 35-40s; `yes` is the top process on the dashboard |
| 2 | Memory pressure | `./scripts/simulate_memory.sh 88 90` | `HighMemory` fires after about 35-40s |
| 3 | Disk exhaustion | `./scripts/simulate_disk.sh 90 120` | `DiskAlmostFull` for `/mnt/demo-disk`; `DiskWillFillSoon` may fire too |
| 4 | Service failure + recovery | `./scripts/simulate_service_failure.sh` | `ServiceDown` fires, the recovery service restarts `sysmon-demo-web`, the alert resolves |
| 5 | Log error burst | `./scripts/simulate_log_errors.sh 20` | `LogErrorBurst` fires |

Scenario 3 mounts a small 200 MB tmpfs at `/mnt/demo-disk` (needs `sudo`), so your real disk is never filled.
Remove it afterwards with `./scripts/cleanup.sh`.

### Incident reporting

```bash
cat data/incidents.csv                 # event log
curl -s localhost:5001/incidents | python3 -m json.tool
docker logs sysmon-recovery            # what the recovery service did
```

Example (from scenario 4):

```
timestamp,incident_id,event,alertname,severity,target,status,detail
...,INC-20261219-204951-001,opened,ServiceDown,critical,demo-web,open,Service demo-web is down
...,INC-20261219-204951-001,recovery_attempted,ServiceDown,critical,demo-web,recovering,restarted container sysmon-demo-web
...,INC-20261219-204951-001,resolved,ServiceDown,critical,demo-web,resolved,time_to_recover_s=2
```

### Why the recovery is "controlled"
- Only alerts named in `recovery/actions.json` can trigger an action.
- Only containers on that alert's allow-list can be restarted (anything else is logged as `recovery_skipped`).
- 30 s cool-down between restarts and at most 3 per hour per container, after which the incident is marked
  `escalate` for a human.
- `DRY_RUN: "1"` in `docker-compose.yml` logs actions without executing them.
- Alerts with no configured action (CPU, memory, disk) are only recorded, never "fixed" automatically.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SERVICES` | (none) | `name=http://url`, `name=tcp://host:port`, `name=proc:processname`, `name=systemd:unit` |
| `DISK_PATHS` | `/` | comma-separated mount points |
| `LOG_FILES` | `/var/log/syslog` | comma-separated files to scan |
| `LOG_PATTERN` | error/failed/critical/panic/... | regex for "error" lines |
| `TOP_N` | 5 | processes reported per ranking |

`scripts/run_agent.sh` sets sensible demo defaults. A `systemd:` check on a machine not booted with systemd is
reported as "unknown" (metric omitted) rather than DOWN.

## What was tested, and what was not

Tested in a Linux sandbox:
- exporter: CPU burn (top process detected), memory pressure, log error counting, service up/down for http/tcp/process, disk fill on a tmpfs
- recovery service: firing / repeat / resolved flow, allow-list rejection, incident CSV, and the Docker restart request (against a fake Docker API socket)
- all YAML/JSON configs parse; `docker compose config` accepts the compose file

Not tested before delivery (do these on your machine and note the results):
- the container stack itself (`docker compose up`): Prometheus, Alertmanager, Grafana and the end-to-end alert path
- `promtool check rules` / `check config` on the Prometheus files
- how the Grafana dashboard renders
- Docker Desktop reaching the agent via `host.docker.internal`

## Troubleshooting

- **Target `sysmon-agent` is DOWN:** the agent must be running and Prometheus must reach the host. Run `hostname -I`
  in Ubuntu and, if needed, replace `host.docker.internal:8000` in `prometheus/prometheus.yml` with `<that-ip>:8000`,
  then `docker compose restart prometheus`.
- **Alerts fire but no incidents appear:** `docker logs sysmon-alertmanager` and `docker logs sysmon-recovery`.
- **`/var/log/syslog` missing in WSL:** harmless. The demo uses `logs/app.log`. For a real syslog: `sudo apt install rsyslog`.
- **Grafana shows "No data":** check the Prometheus target first; the dashboard just queries Prometheus.
- **Recovery cannot restart the container:** confirm `/var/run/docker.sock` exists and the container is named `sysmon-demo-web`.

## Resume entry (keep only what you ran and verified)

**Linux Server Reliability & Monitoring System** | Python, Linux, Prometheus, Grafana, Docker, Bash
- Built a Python monitoring agent exposing CPU, memory, disk, network, process and service-health metrics to Prometheus.
- Created Grafana dashboards and Prometheus alert rules (including predictive disk-full alerts) for resource exhaustion and service failures.
- Implemented an allow-listed automated recovery service with restart limits and a CSV incident log (timestamp, severity, status, time to recover).
- Validated the system with scripted failure scenarios: CPU saturation, memory pressure, disk exhaustion, service crash and log error bursts.
