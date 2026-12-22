#!/usr/bin/env bash
# Scenario 5 - Error burst in a log file.
# Usage: simulate_log_errors.sh [count=20]
set -euo pipefail
cd "$(dirname "$0")/.."
COUNT="${1:-20}"
mkdir -p logs
for i in $(seq "$COUNT"); do
  echo "$(date '+%F %T') ERROR payment-service: connection to db failed (attempt $i)" >> logs/app.log
done
echo "[logs] wrote $COUNT error lines to logs/app.log"
