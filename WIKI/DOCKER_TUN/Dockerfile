ARG BASE_IMAGE=ubuntu22-dev-env
FROM ${BASE_IMAGE}

USER root
COPY bin/sing-box /usr/local/bin/sing-box
COPY sing-box.json /etc/sing-box/docker-tun.json
COPY entrypoint.sh /usr/local/sbin/docker-tun-entrypoint
COPY status.py /usr/local/bin/docker-tun-status
COPY config.py policy.py /usr/local/lib/docker-tun/
RUN test -x /usr/bin/python3 && test -x /usr/sbin/ip && command -v curl >/dev/null \
    && /usr/bin/python3 -I /usr/local/lib/docker-tun/config.py /etc/sing-box/docker-tun.json \
    && chmod 0755 /usr/local/bin/sing-box /usr/local/sbin/docker-tun-entrypoint \
    /usr/local/bin/docker-tun-status \
    && /usr/local/bin/sing-box check -c /etc/sing-box/docker-tun.json

ENTRYPOINT ["/usr/local/sbin/docker-tun-entrypoint"]
