#!/bin/bash
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

config=/etc/sing-box/docker-tun.json
tun=sing-tun0
table=2022
direct_cidrs=(
    10.0.0.0/8
    172.16.0.0/12
    192.168.0.0/16
    169.254.0.0/16
    224.0.0.0/24
)
proxy_pid=
sshd_pid=

die() {
    printf 'docker-tun: %s\n' "$1" >&2
    exit 1
}

cleanup() {
    trap '' INT TERM
    local pid
    for pid in "$sshd_pid" "$proxy_pid"; do
        [[ -z $pid ]] || kill "$pid" 2>/dev/null || true
    done
    for pid in "$sshd_pid" "$proxy_pid"; do
        [[ -z $pid ]] || wait "$pid" 2>/dev/null || true
    done
}

[[ $EUID == 0 ]] || die 'The container entrypoint requires root.'
[[ -c /dev/net/tun ]] || die 'Start Docker with --device=/dev/net/tun.'
for scope in all default; do
    ipv6_setting="/proc/sys/net/ipv6/conf/$scope/disable_ipv6"
    [[ ! -e $ipv6_setting || $(<"$ipv6_setting") == 1 ]] \
        || die 'Disable IPv6 for all and default interfaces.'
done

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Remove matching policy rules if the network namespace was reused.
for legacy_rule in '100 192.168.5.0/24' '101 172.17.0.0/16' '104 224.0.0.0/4'; do
    read -r priority cidr <<< "$legacy_rule"
    while ip -4 rule del priority "$priority" to "$cidr" lookup main 2>/dev/null; do
        :
    done
done
priority=100
for cidr in "${direct_cidrs[@]}"; do
    while ip -4 rule del priority "$priority" to "$cidr" lookup main 2>/dev/null; do
        :
    done
    ((priority += 1))
done
while ip -4 rule del priority 110 lookup "$table" 2>/dev/null; do
    :
done
ip -4 route flush table "$table" 2>/dev/null || true

# Keep the terminal route in place even when the TUN device disappears.
ip -4 route add unreachable default table "$table" metric 32767
priority=100
for cidr in "${direct_cidrs[@]}"; do
    ip -4 rule add priority "$priority" to "$cidr" lookup main
    ((priority += 1))
done
ip -4 rule add priority 110 lookup "$table"

install -d -m 0755 /run/sshd
ssh-keygen -A
/usr/sbin/sshd -t

/usr/local/bin/sing-box run -c "$config" &
proxy_pid=$!

for ((attempt = 0; attempt < 50; attempt++)); do
    kill -0 "$proxy_pid" 2>/dev/null || die 'sing-box exited during startup.'
    if [[ $(ip -4 -o addr show dev "$tun" 2>/dev/null) == *' inet 172.31.255.1/30 '* ]]; then
        break
    fi
    sleep 0.2
done
(( attempt < 50 )) || die 'Timed out waiting for the TUN interface.'

ip -4 route add default dev "$tun" table "$table" metric 10
[[ $(ip -4 route get 8.8.8.8) == *" dev $tun "* ]] || die 'Public IPv4 route does not use TUN.'
[[ $(ip -4 route get 192.168.5.34) == *' dev eth0 '* ]] || die 'SOCKS5 route does not use eth0.'

/usr/sbin/sshd -D -e &
sshd_pid=$!
status=0
wait -n -p exited_pid "$proxy_pid" "$sshd_pid" || status=$?
[[ ${exited_pid:-} != "$proxy_pid" ]] || die 'sing-box exited. Stopping the container.'
exit "$status"
