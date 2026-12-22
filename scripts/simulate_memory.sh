#!/usr/bin/env bash
# Scenario 2 - Memory pressure. Allocates RAM until usage reaches a target %, holds it, then frees it.
# Usage: simulate_memory.sh [target_percent=88] [hold_seconds=90]   (target is capped at 92 for safety)
set -euo pipefail
TARGET="${1:-88}"
HOLD="${2:-90}"
python3 - "$TARGET" "$HOLD" <<'PY'
import sys, time

target, hold = float(sys.argv[1]), float(sys.argv[2])
if target > 92:
    sys.exit("refusing target above 92% - it could trigger the OOM killer")

def used_pct():
    m = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":")
        m[k] = int(v.split()[0])
    return 100.0 * (m["MemTotal"] - m["MemAvailable"]) / m["MemTotal"]

CHUNK = 64 * 1024 * 1024
chunks = []
print(f"[mem] memory in use now: {used_pct():.1f}% - allocating up to {target:.0f}%")
try:
    while used_pct() < target:
        b = bytearray(CHUNK)
        for i in range(0, CHUNK, 4096):   # touch every page so it is really resident
            b[i] = 1
        chunks.append(b)
except MemoryError:
    print("[mem] allocation failed - stopping early")
print(f"[mem] holding {len(chunks) * 64} MB at {used_pct():.1f}% for {hold:.0f}s")
time.sleep(hold)
print("[mem] releasing memory")
PY
