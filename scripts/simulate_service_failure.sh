#!/usr/bin/env bash
# Scenario 4 - Service failure. Stops the demo web container.
# Expected: ServiceDown fires after ~15-30s, the recovery service restarts the container,
#           and the incident appears in data/incidents.csv.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "[service] stopping sysmon-demo-web at $(date +%T)"
docker stop sysmon-demo-web
echo "[service] stopped. Watch: tail -f data/incidents.csv   |   http://localhost:9090/alerts"
