# WSL-wide proxy controls. Source from ~/.bashrc.
_xq_proxy_clear_env() {
  unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY no_proxy NO_PROXY
}

# The exit IP under the label $1; when neither site answers, the label and the hint $2 on stderr, status 1.
_xq_proxy_public_ip() {
  local label="$1" hint="$2" query_url public_ip
  for query_url in https://api.ipify.org https://icanhazip.com; do
    if public_ip="$(command curl --disable -4 --silent --fail --connect-timeout 3 --max-time 8 "$query_url" 2>/dev/null)" &&
      [[ "$public_ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
      printf '%s：%s\n' "$label" "$public_ip"
      return 0
    fi
  done
  printf '%s：获取失败，%s\n' "$label" "$hint" >&2
  return 1
}

xq_proxyon() {
  if (( $# )); then
    printf '用法：xq_proxyon（使用 Karing 全代理端口 4066）\n' >&2
    return 2
  fi
  if sudo /usr/local/sbin/xq-proxyctl on; then
    _xq_proxy_clear_env
    _xq_proxy_public_ip '公网出口 IP' '请检查隧道或上游代理。'
  else
    return 1
  fi
}

xq_proxyoff() {
  if (( $# )); then return 2; fi
  if sudo /usr/local/sbin/xq-proxyctl off; then
    _xq_proxy_clear_env
    # OFF has completed: an exit IP that cannot be looked up is reported, not a failure of OFF.
    _xq_proxy_public_ip '直连出口 IP' '代理已关闭；原网络可能不通，或这两个查询站点直连不可达。' || true
  else
    return 1
  fi
}

xq_proxystatus() {
  if (( $# )); then
    printf '用法：xq_proxystatus（不带参数）\n' >&2
    return 2
  fi
  sudo /usr/local/sbin/xq-proxyctl status
}

# Discard legacy per-process proxy URLs after reloading a shell while TUN mode is ON.
if [[ -r /run/xq-proxy-enabled ]]; then
  _xq_proxy_clear_env
fi
