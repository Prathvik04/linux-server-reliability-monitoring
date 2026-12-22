#!/usr/bin/env bash
# Scenario 1 - High CPU. Starts one 'yes' process per core for N seconds.
# Usage: simulate_cpu.sh [seconds=90]
set -euo pipefail
DURATION="${1:-90}"
N="$(nproc)"
echo "[cpu] starting $N burner process(es) named 'yes' for ${DURATION}s"
pids=()
for _ in $(seq "$N"); do
  yes > /dev/null &
  pids+=($!)
done
trap 'kill "${pids[@]}" 2>/dev/null || true; echo "[cpu] burners stopped"' EXIT INT TERM
sleep "$DURATION"
