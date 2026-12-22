#!/usr/bin/env bash
# Scenario 3 - Disk exhaustion. Uses a small dedicated tmpfs so your real disk is never touched.
# Usage: simulate_disk.sh [target_percent=90] [hold_seconds=120]
set -euo pipefail
TARGET="${1:-90}"
HOLD="${2:-120}"
MNT="${DEMO_DISK:-/mnt/demo-disk}"
SIZE_MB="${DEMO_DISK_SIZE_MB:-200}"

if (( TARGET > 98 )); then echo "refusing target above 98%"; exit 1; fi

if ! mountpoint -q "$MNT"; then
  echo "[disk] mounting a ${SIZE_MB}MB tmpfs at $MNT (needs sudo)"
  sudo mkdir -p "$MNT"
  sudo mount -t tmpfs -o "size=${SIZE_MB}m" tmpfs "$MNT"
  sudo chmod 777 "$MNT"
fi

cleanup() { rm -f "$MNT/fill.bin"; echo "[disk] fill file removed"; }
trap cleanup EXIT INT TERM

read -r total used < <(df -B1 --output=size,used "$MNT" | tail -1)
need=$(( total * TARGET / 100 - used ))
if (( need <= 0 )); then echo "[disk] already at or above ${TARGET}%"; exit 0; fi

echo "[disk] writing $(( need / 1048576 )) MB to reach ~${TARGET}%"
fallocate -l "$need" "$MNT/fill.bin" 2>/dev/null || dd if=/dev/zero of="$MNT/fill.bin" bs=1M count=$(( need / 1048576 )) status=none
df -h "$MNT" | tail -1
echo "[disk] holding for ${HOLD}s"
sleep "$HOLD"
