#!/bin/bash
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

config=/etc/sing-box/docker-tun.json
libdir=/usr/local/lib/docker-tun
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

config_values=$(python3 -I "$libdir/config.py" "$config")
read -r tun tun_address upstream_ip upstream_port <<< "$config_values"
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

/usr/local/bin/sing-box check -c "$config"
uplink=$(python3 -I "$libdir/policy.py" prepare "$tun" "$tun_address" "$upstream_ip" "${direct_cidrs[@]}")

install -d -m 0755 /run/sshd
ssh-keygen -A
/usr/sbin/sshd -t

/usr/local/bin/sing-box run -c "$config" &
proxy_pid=$!
python3 -I "$libdir/policy.py" wait "$tun" "$tun_address" "$proxy_pid"
python3 -I "$libdir/policy.py" attach "$tun" "$upstream_ip" "$uplink"

/usr/sbin/sshd -D -e &
sshd_pid=$!
status=0
wait -n -p exited_pid "$proxy_pid" "$sshd_pid" || status=$?
[[ ${exited_pid:-} != "$proxy_pid" ]] || die 'sing-box exited. Stopping the container.'
exit "$status"
