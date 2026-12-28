#!/usr/bin/env bash
# Virtual test network: a client with three separate links to one server.
#   midpd-cli  if1,if2,if3  <== veth pairs ==>  midpd-srv (10.99.0.1)
# Speeds are set by testbed/server.py, so this works even without tc netem.
set -euo pipefail
C=midpd-cli S=midpd-srv
down() { ip netns del $C 2>/dev/null || true; ip netns del $S 2>/dev/null || true; }
up() {
  down
  ip netns add $C; ip netns add $S
  ip -n $C link set lo up; ip -n $S link set lo up
  ip -n $S addr add 10.99.0.1/32 dev lo
  for n in 1 2 3; do
    ip link add if$n netns $C type veth peer name sv$n netns $S
    ip -n $C addr add 10.10.$n.2/24 dev if$n
    ip -n $S addr add 10.10.$n.1/24 dev sv$n
    ip -n $C link set if$n up; ip -n $S link set sv$n up
    # One routing table per interface (source-based routing, section 4.4) ...
    ip -n $C route add default via 10.10.$n.1 dev if$n table $((100+n))
    ip -n $C rule add from 10.10.$n.2 table $((100+n))
    # ... and a route that SO_BINDTODEVICE sockets can use.
    ip -n $C route add 10.99.0.1/32 via 10.10.$n.1 dev if$n metric $((100+n))
  done
  ip netns exec $C sysctl -qw net.ipv4.conf.all.rp_filter=2 || true
  echo "Ready. Client interfaces: if1 if2 if3. Server: http://10.99.0.1:8080/"
}
case "${1:-up}" in
  up) up ;;
  down) down ;;
  *) echo "usage: sudo $0 up|down" >&2; exit 1 ;;
esac
