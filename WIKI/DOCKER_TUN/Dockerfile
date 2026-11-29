ARG BASE_IMAGE=ubuntu22-dev-env
FROM ${BASE_IMAGE}

USER root
COPY bin/sing-box /usr/local/bin/sing-box
COPY sing-box.json /etc/sing-box/docker-tun.json
COPY entrypoint.sh /usr/local/sbin/docker-tun-entrypoint
RUN chmod 0755 /usr/local/bin/sing-box /usr/local/sbin/docker-tun-entrypoint \
    && /usr/local/bin/sing-box check -c /etc/sing-box/docker-tun.json

ENTRYPOINT ["/usr/local/sbin/docker-tun-entrypoint"]
