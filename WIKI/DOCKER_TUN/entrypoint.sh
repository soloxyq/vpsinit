#!/bin/bash
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

config=/etc/sing-box/docker-tun.json
running=/run/docker-tun.json    # the bytes of $config that config.py read and accepted: the core gets these
loaded=/run/docker-tun.loaded   # SHA-256 of the configuration and of the binary the core was started with
state=/run/docker-tun.state     # what became of the last start of the core, for docker-tun-status
proc=/proc
libdir=/usr/local/lib/docker-tun
core=/usr/local/bin/sing-box
sshd=/usr/sbin/sshd
poll=1              # seconds between liveness checks
unusable=3          # exit status of "policy.py prepare": policy in force, configuration not usable with it
restart_delay=2     # seconds before a failed core starts again; doubles up to restart_max
restart_max=30
stable_after=60     # seconds of uptime that reset the delay
sshd_retry=10       # seconds between attempts to start sshd while SSH is down
# The core runs as docker-tun-core (UID and GID 990, made in the image), so that it cannot change what root runs:
# this script, policy.py, the HEALTHCHECK's docker-tun-status. It keeps NET_ADMIN and NET_RAW alone, carried past
# exec as ambient capabilities, with no supplementary group and no way to gain more.
core_id=990
confine=(setpriv --reuid="$core_id" --regid="$core_id" --clear-groups
         --inh-caps=-all,+net_admin,+net_raw --ambient-caps=-all,+net_admin,+net_raw
         --bounding-set=-all,+net_admin,+net_raw --no-new-privs --)
proxy_pid=
sshd_pid=
sshd_next=0         # SECONDS from which sshd may be started again
sshd_started=0      # SECONDS at which the running sshd was started
sshd_trouble=       # what went wrong with sshd last, so that a lasting fault is logged once
keygen_trouble=     # what went wrong with ssh-keygen -A last, likewise logged once
pause=              # the sleep between two starts of the core
step=               # the step of a start that failed: config, check, record, tun or attach; exited once ready
failures=0          # starts in a row that did not last stable_after

log() { printf 'docker-tun: %s\n' "$1" >&2; }

# One line for docker-tun-status, replaced as a whole and written only when the core changes state:
# "starting", "ready PID STARTTIME" or "down NEXT_START FAILURES STEP STATUS". A line that cannot be
# written goes, rather than stay behind as if it were current.
note() {
    printf '%s\n' "$1" > "$state.new" && mv -f -- "$state.new" "$state" && return
    rm -f -- "$state" "$state.new" 2>/dev/null || true
    log "cannot record the state of the core in $state; docker-tun-status leaves it out"
}

die() {
    log "$1"
    exit 1
}

running() { [[ -n $1 ]] && kill -0 "$1" 2>/dev/null; }

cleanup() {
    trap '' INT TERM
    local pid
    for pid in "$sshd_pid" "$proxy_pid" "$pause"; do
        [[ -z $pid ]] || kill "$pid" 2>/dev/null || true
    done
    for pid in "$sshd_pid" "$proxy_pid" "$pause"; do
        [[ -z $pid ]] || wait "$pid" 2>/dev/null || true
    done
}

# These run in conditions, where errexit is off: each step has to return its own failure.
read_config() {
    local values
    values=$(python3 -I "$libdir/config.py" "$config" --copy-to "$running") || return
    read -r tun tun_address upstream_ip upstream_port <<< "$values"
    [[ -n $upstream_port ]]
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

# Policy, check, record and core all take the one copy that config.py read, whatever happens to
# $config meanwhile.
start_core() {
    local digest binary
    started=$SECONDS
    step=config
    ensure_policy || return
    step=check
    "$core" check -c "$running" || return
    step=record
    digest=$(sha256sum < "$running") || return
    binary=$(sha256sum < "$core") || return
    # Replaced by rename so that a concurrent HEALTHCHECK never reads a truncated record.
    printf '%s\n%s\n' "${digest%% *}" "${binary%% *}" > "$loaded.new" || return
    mv -f -- "$loaded.new" "$loaded" || return
    # On stdin, so that a SIGHUP cannot make the core read a file again: such a reload makes the TUN
    # anew, without the route that attach puts in table 2022. With stdin it fails and changes nothing.
    # Without the descriptor that the loop below waits on: nothing of root's is the core's to write to.
    "${confine[@]}" "$core" run -c stdin < "$running" {idle}<&- &
    proxy_pid=$!
    step=tun
    python3 -I "$libdir/policy.py" wait "$tun" "$tun_address" "$proxy_pid" || return
    step=attach
    python3 -I "$libdir/policy.py" attach "$tun" "$upstream_ip" "$uplink"
}

try_core() {
    local stat fields
    note starting
    if start_core; then
        step=exited
        log "ready: $tun $tun_address, SOCKS5 $upstream_ip:$upstream_port via $uplink"
        # Its start time tells this core from a later process with the same PID.
        if read -r stat 2>/dev/null < "$proc/$proxy_pid/stat"; then
            read -ra fields <<< "${stat##*) }"
            note "ready $proxy_pid ${fields[19]}"
        fi
    else
        log "sing-box did not become ready (step $step); public traffic stays refused"
        ! running "$proxy_pid" || kill -KILL "$proxy_pid" 2>/dev/null || true
    fi
}

# sshd is looked after as the core is: a configuration that sshd -t rejects, or host keys that cannot
# be made, keep SSH closed until it is repaired (with docker exec), and take nothing else down. It
# forks only while SSH is down. SECONDS follows the wall clock, so every wait on it is also bounded by
# its own length.
start_sshd() {
    local error made key_err out
    sshd_next=$((SECONDS + sshd_retry))
    if ! error=$(install -d -m 0755 /run/sshd 2>&1); then
        error="sshd lacks its run directory; SSH stays closed until it is repaired: ${error:-no message}"
        [[ $error == "$sshd_trouble" ]] || log "$error"
        sshd_trouble=$error
        return
    fi
    # Fill in missing default host keys where possible, then still let sshd -t judge whether the
    # keys that already exist satisfy its actual HostKey configuration.
    exec {out}<> <(:)
    if key_err=$(ssh-keygen -A 2>&1 >&"$out") && [[ -z $key_err ]]; then
        printf '\0' >&"$out"
        IFS= read -rd '' -u "$out" made || true
        exec {out}<&-
        made=${made%$'\n'}
        [[ -z $made ]] || log "$made"
        keygen_trouble=
    else
        exec {out}<&-
        key_err="ssh-keygen could not make all default host keys: ${key_err:-no message}"
        key_err=${key_err//.XXXX??????/}
        [[ $key_err == "$keygen_trouble" ]] || log "$key_err"
        keygen_trouble=$key_err
    fi
    if error=$("$sshd" -t 2>&1); then
        "$sshd" -D -e &
        sshd_pid=$!
        sshd_started=$SECONDS
        return
    fi
    error="sshd rejects its configuration; SSH stays closed until it is repaired: ${error:-no message}"
    [[ $error == "$sshd_trouble" ]] || log "$error"
    sshd_trouble=$error
}

sshd_down() {
    local status=0 said error
    if [[ -n $sshd_pid ]]; then
        wait "$sshd_pid" || status=$?
        sshd_pid=
        if (( SECONDS - sshd_started < sshd_retry && SECONDS >= sshd_started )); then
            # A configuration broken and reloaded, or a port or address it cannot bind: sshd -t tells which, in
            # the words of start_sshd, which then has nothing new to log.
            if error=$("$sshd" -t 2>&1); then
                said="sshd exited right after it started (status $status): is port 22 taken, or an address it cannot bind? Trying again every ${sshd_retry}s"
            else
                said="sshd rejects its configuration; SSH stays closed until it is repaired: ${error:-no message}"
            fi
        else
            said="sshd exited (status $status); starting it again"
        fi
        [[ $said == "$sshd_trouble" ]] || log "$said"
        sshd_trouble=$said
    fi
    (( SECONDS < sshd_next && sshd_next - SECONDS <= sshd_retry )) || start_sshd
}

look_after_sshd() {
    if ! running "$sshd_pid"; then
        sshd_down
    elif [[ -n $sshd_trouble ]] && (( SECONDS - sshd_started >= sshd_retry || SECONDS < sshd_started )); then
        log 'sshd has stayed up; SSH is open again'
        sshd_trouble=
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

# What the loop below waits on, between its looks: nothing is ever written here. Opened before the
# first core, which is started without it.
exec {idle}<> <(:)

# SSH follows the first attempt to start the core, whatever came of it: the policy above already
# refuses public traffic, and SSH from the LAN is the way in to repair a core that will not start.
try_core
start_sshd

# A failure of the core or of sshd ends no session: each starts again in place, while the guard
# refuses public traffic. Only a policy that cannot be ensured, or a signal, ends the container.
# No "wait -n": bash 5.1 loses the exit of a job that a signal killed before the call, while
# "wait PID" still returns its status. And no process per poll: a script that cannot fork ends.
delay=$restart_delay
while :; do
    look_after_sshd
    if running "$proxy_pid"; then
        read -rt "$poll" -u "$idle" || true
        continue
    fi
    outcome='did not start' code=-
    if [[ -n $proxy_pid ]]; then
        code=0
        wait "$proxy_pid" || code=$?
        outcome="exited (status $code)"
    fi
    proxy_pid=
    if (( SECONDS - started < stable_after )); then
        failures=$((failures + 1))
    else
        delay=$restart_delay failures=1
    fi
    printf -v now '%(%s)T' -1
    note "down $((now + delay)) $failures $step $code"
    log "sing-box $outcome, public traffic is refused; next start in ${delay}s"
    sleep "$delay" &
    pause=$!
    while running "$pause"; do                  # sshd is looked after during the pause as well
        look_after_sshd
        read -rt "$poll" -u "$idle" || true
    done
    wait "$pause" || true                       # a killed sleep must not end the container
    pause=
    delay=$((delay * 2 < restart_max ? delay * 2 : restart_max))
    try_core
done
