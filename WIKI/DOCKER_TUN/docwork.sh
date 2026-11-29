#!/bin/sh
exec docker run -d \
  --name my-vscode-sandbox \
  --network bridge --dns 8.8.8.8 \
  --device=/dev/net/tun --cap-add=NET_ADMIN \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --init \
  -p 16798:22 \
  -v /home/xuqian:/home/xuqian \
  --restart always \
  ubuntu22-dev-env-tun:checked
