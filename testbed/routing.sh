#!/usr/bin/env bash
# Source-based routing on a real laptop: one routing table per interface.
#   sudo testbed/routing.sh up wlan0 usb0      sudo testbed/routing.sh down wlan0 usb0
set -euo pipefail
action=${1:?up or down}; shift
table=100
for dev in "$@"; do
  table=$((table+1))
  while ip rule del table $table 2>/dev/null; do :; done
  ip route flush table $table 2>/dev/null || true
  [ "$action" = down ] && continue
  src=$(ip -4 -o addr show dev "$dev" | awk '{print $4; exit}' | cut -d/ -f1)
  gw=$(ip -4 route show default dev "$dev" | awk '/via/ {print $3; exit}')
  if [ -z "$src" ] || [ -z "$gw" ]; then echo "$dev: no address or gateway" >&2; exit 1; fi
  ip route add default via "$gw" dev "$dev" table $table
  ip rule add from "$src" table $table
  echo "$dev: $src via $gw (table $table)"
done
