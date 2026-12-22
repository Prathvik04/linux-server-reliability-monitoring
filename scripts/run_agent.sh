#!/usr/bin/env bash
# Start the monitoring agent (exporter) on the Linux host.
set -euo pipefail
cd "$(dirname "$0")/.."

[ -d venv ] && source venv/bin/activate
mkdir -p logs && touch logs/app.log

export DISK_PATHS="${DISK_PATHS:-/,/mnt/demo-disk}"
export SERVICES="${SERVICES:-demo-web=http://localhost:8080}"
export LOG_FILES="${LOG_FILES:-$PWD/logs/app.log,/var/log/syslog}"

echo "disks:    $DISK_PATHS"
echo "services: $SERVICES"
echo "logs:     $LOG_FILES"
exec python3 agent/exporter.py
