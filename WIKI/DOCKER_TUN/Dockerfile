ARG BASE_IMAGE=ubuntu22-dev-env
FROM ${BASE_IMAGE}

USER root
COPY bin/sing-box /usr/local/bin/sing-box
COPY sing-box.json /etc/sing-box/docker-tun.json
COPY entrypoint.sh /usr/local/sbin/docker-tun-entrypoint
COPY status.py /usr/local/bin/docker-tun-status
COPY config.py policy.py /usr/local/lib/docker-tun/
RUN test -x /usr/bin/python3 && test -x /usr/sbin/ip && test -x /usr/sbin/sshd \
    && command -v curl >/dev/null && command -v setpriv >/dev/null \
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
