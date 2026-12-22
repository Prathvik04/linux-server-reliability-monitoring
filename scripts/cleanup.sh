#!/usr/bin/env bash
# Remove the demo tmpfs used by simulate_disk.sh.
set -euo pipefail
MNT="${DEMO_DISK:-/mnt/demo-disk}"
if mountpoint -q "$MNT"; then sudo umount "$MNT"; fi
sudo rmdir "$MNT" 2>/dev/null || true
echo "cleaned up $MNT"
