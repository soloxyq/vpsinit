# Source from ~/.bashrc after legacy proxy functions. This file defines helpers;
# it never starts a service merely by being sourced.
_xq_tun_in_namespace() {
  [[ /proc/self/ns/net -ef /run/netns/xq-tun ]]
}

_xq_tun_clear_proxy_env() {
  unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY
  unset all_proxy ALL_PROXY no_proxy NO_PROXY ftp_proxy FTP_PROXY
}

_xq_proxy_require_owner() {
  if (( EUID != 1006 )); then
    printf '这些代理入口仅允许 xuqian（UID 1006）使用。\n' >&2
    return 1
  fi
}

_xq_tun_prompt() {
  if [[ $- == *i* ]] && _xq_tun_in_namespace; then
    case "${PS1-}" in
      '[TUN] '*) ;;
      *) PS1="[TUN] ${PS1-\u@\h:\w\$ }" ;;
    esac
  fi
}

xq_tun() {
  /usr/local/bin/xq_tun "$@"
}

xq_proxyon() {
  _xq_proxy_require_owner || return 1
  if (( $# != 0 )); then
    printf '用法：xq_proxyon（开启 xuqian 全部宿主会话的用户级 TUN）\n' >&2
    return 2
  fi
  if _xq_tun_in_namespace; then
    printf '当前是独立 xq_tun 环境；请先 exit 回到宿主，再管理用户级开关。\n' >&2
    return 2
  fi
  if /usr/bin/sudo /usr/local/sbin/xq-user-proxyctl on; then
    _xq_tun_clear_proxy_env
    local public_ip site
    # Some networks reset api.ipify.org; either answer is the exit address.
    for site in https://icanhazip.com https://api.ipify.org; do
      if public_ip=$(/usr/bin/curl --disable -4 --fail --silent --show-error \
        --proxy '' --noproxy '*' --connect-timeout 4 --max-time 8 "$site"); then
        printf '公网出口 IP：%s\n' "$public_ip"
        return 0
      fi
    done
    # 3, not 1: the switch is on and checked; only the lookup of the exit failed.
    printf '用户级代理已开启，但公网出口查询失败；防直连规则保持开启，可用 xq_proxystatus 核对。\n' >&2
    return 3
  fi
  return 1
}

xq_proxyoff() {
  _xq_proxy_require_owner || return 1
  if (( $# != 0 )); then
    printf '用法：xq_proxyoff（关闭 xuqian 全部宿主会话的用户级 TUN）\n' >&2
    return 2
  fi
  if _xq_tun_in_namespace; then
    printf '当前是独立 xq_tun 环境；请先 exit 回到宿主，再管理用户级开关。\n' >&2
    return 2
  fi
  if /usr/bin/sudo /usr/local/sbin/xq-user-proxyctl off; then
    _xq_tun_clear_proxy_env
    return 0
  fi
  return 1
}

xq_proxystatus() {
  _xq_proxy_require_owner || return 1
  if (( $# > 1 )) || { (( $# == 1 )) && [[ $1 != --quick ]]; }; then
    printf '用法：xq_proxystatus [--quick]（--quick 省略开启后行为的说明）\n' >&2
    return 2
  fi
  if _xq_tun_in_namespace; then
    if (( $# != 0 )); then
      printf '独立 xq_tun 环境的状态没有 --quick；请直接执行 xq_proxystatus。\n' >&2
      return 2
    fi
    /usr/local/bin/xq_tun status
  else
    /usr/bin/sudo /usr/local/sbin/xq-user-proxyctl status "$@"
  fi
}

# Nested interactive Bash shells get the same visible network indicator, but
# do not inherit the entry shell's permission to return to its host parent.
if _xq_tun_in_namespace; then
  _xq_tun_clear_proxy_env
  _xq_tun_prompt
fi
