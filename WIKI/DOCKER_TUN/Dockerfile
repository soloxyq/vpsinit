ARG BASE_IMAGE=ubuntu22-dev-env
FROM ${BASE_IMAGE}

USER root
COPY bin/sing-box /usr/local/bin/sing-box
COPY sing-box.json /etc/sing-box/docker-tun.json
COPY entrypoint.sh /usr/local/sbin/docker-tun-entrypoint
COPY status.py /usr/local/bin/docker-tun-status
COPY config.py policy.py /usr/local/lib/docker-tun/
# The base has to bring iptables and the core's account: rebuild.sh holds the image's packages and accounts
# against those of the container it was made from, so they cannot be added here.
RUN test -x /usr/bin/python3 && test -x /usr/sbin/ip && test -x /usr/sbin/sshd \
    && command -v curl >/dev/null && command -v setpriv >/dev/null \
    && { test -x /usr/sbin/iptables-legacy-save && test -x /usr/sbin/iptables-legacy-restore \
         && [ "$(getent passwd docker-tun-core | cut -d: -f3,4)" = 990:990 ] \
         && [ "$(getent passwd 990 | cut -d: -f1)" = docker-tun-core ] \
         && [ "$(getent group 990 | cut -d: -f1)" = docker-tun-core ] \
         || { echo 'docker-tun: 基底镜像缺 iptables 或账号 docker-tun-core（UID、GID 990），见 README「重建镜像」的准备一步' >&2; exit 1; }; } \
    && /usr/bin/python3 -I /usr/local/lib/docker-tun/config.py /etc/sing-box/docker-tun.json \
    && chmod 0755 /usr/local/bin/sing-box /usr/local/sbin/docker-tun-entrypoint \
    /usr/local/bin/docker-tun-status \
    && chmod 0644 /etc/sing-box/docker-tun.json /usr/local/lib/docker-tun/config.py \
    /usr/local/lib/docker-tun/policy.py \
    && /usr/local/bin/sing-box check -c /etc/sing-box/docker-tun.json

# Local state only, no network traffic. Plain Docker shows the result and takes no action.
HEALTHCHECK --interval=60s --timeout=15s --start-period=30s --retries=2 \
    CMD ["/usr/local/bin/docker-tun-status", "--local"]

ENTRYPOINT ["/usr/local/sbin/docker-tun-entrypoint"]
