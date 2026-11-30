#!/bin/bash
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

config=/etc/sing-box/docker-tun.json
loaded=/run/docker-tun.loaded   # SHA-256 of the configuration the core was started with
libdir=/usr/local/lib/docker-tun
core=/usr/local/bin/sing-box
sshd=/usr/sbin/sshd
poll=1              # seconds between liveness checks
unusable=3          # exit status of "policy.py prepare": policy in force, configuration not usable with it
restart_delay=2     # seconds before a failed core starts again; doubles up to restart_max
restart_max=30
stable_after=60     # seconds of uptime that reset the delay
# Root without the rest of Docker's default capabilities, as in the unit of the VPS scheme.
confine=(setpriv --inh-caps=-all --ambient-caps=-all --bounding-set=-all,+net_admin,+net_raw --no-new-privs --)
proxy_pid=
sshd_pid=

log() { printf 'docker-tun: %s\n' "$1" >&2; }

die() {
    log "$1"
    exit 1
}

running() { [[ -n $1 ]] && kill -0 "$1" 2>/dev/null; }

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

# These run in conditions, where errexit is off: each step has to return its own failure.
read_config() {
    local values
    values=$(python3 -I "$libdir/config.py" "$config") || return
    read -r tun tun_address upstream_ip upstream_port <<< "$values"
}

# Guard and rules, created or put back. Without them nothing else may run here. A configuration that
# cannot be read or used does not stand in their way: it only keeps the core down until it is repaired.
ensure_policy() {
    local status=0
    if read_config; then
        uplink=$(python3 -I "$libdir/policy.py" prepare "$tun" "$tun_address" "$upstream_ip") || status=$?
    else
        python3 -I "$libdir/policy.py" prepare || status=$?
        (( status )) || status=$unusable
    fi
    case $status in
        0) ;;
        "$unusable") return 1 ;;
        *) die 'The fail-closed policy could not be ensured. Stopping the container.' ;;
    esac
}

start_core() {
    local digest
    started=$SECONDS
    ensure_policy || return
    "$core" check -c "$config" || return
    digest=$(sha256sum < "$config") || return
    printf '%s\n' "${digest%% *}" > "$loaded" || return
    "${confine[@]}" "$core" run -c "$config" &
    proxy_pid=$!
    python3 -I "$libdir/policy.py" wait "$tun" "$tun_address" "$proxy_pid" || return
    python3 -I "$libdir/policy.py" attach "$tun" "$upstream_ip" "$uplink"
}

try_core() {
    if start_core; then
        log "ready: $tun $tun_address, SOCKS5 $upstream_ip:$upstream_port via $uplink"
    else
        log 'sing-box did not become ready; public traffic stays refused'
        ! running "$proxy_pid" || kill -KILL "$proxy_pid" 2>/dev/null || true
    fi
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

ensure_policy || log 'The configuration is not usable; SSH opens for its repair.'
install -d -m 0755 /run/sshd
ssh-keygen -A
"$sshd" -t

# SSH follows the first attempt to start the core, whatever came of it: the policy above already
# refuses public traffic, and SSH from the LAN is the way in to repair a core that will not start.
try_core
"$sshd" -D -e &
sshd_pid=$!

# A core failure ends no session: the core starts again in place while the guard refuses public
# traffic. No "wait -n": bash 5.1 loses the exit of a job that a signal killed before the call,
# while "wait PID" still returns its status. And no process per poll: a script that cannot fork ends.
exec {idle}<> <(:)                              # nothing is ever written here
delay=$restart_delay
while running "$sshd_pid"; do
    if running "$proxy_pid"; then
        read -rt "$poll" -u "$idle" || true
        continue
    fi
    status=0
    [[ -z $proxy_pid ]] || wait "$proxy_pid" || status=$?
    proxy_pid=
    (( SECONDS - started < stable_after )) || delay=$restart_delay
    log "sing-box is down (status $status), public traffic is refused; next start in ${delay}s"
    sleep "$delay" & wait "$!" || true          # a killed sleep must not end the container
    delay=$((delay * 2 < restart_max ? delay * 2 : restart_max))
    try_core
done
status=0
wait "$sshd_pid" || status=$?
log "sshd exited (status $status). Stopping the container."
exit "$status"
