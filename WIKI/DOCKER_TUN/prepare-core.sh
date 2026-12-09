#!/bin/bash
set -euo pipefail

base_dir=$(cd -- "$(dirname -- "$0")" && pwd)
asset=sing-box-1.14.4-linux-amd64
checksum=699a1b510aa4396b2176d32d1181920399ebf1e267835da6f3b598d0f7c24968

if (( $# > 1 )); then
    echo "Usage: bash $0 [official-linux-amd64.tar.gz]" >&2
    exit 2
fi

stage=$(mktemp -d "$base_dir/.core.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
archive=${1:-"$stage/$asset.tar.gz"}
if (( $# == 0 )); then
    # No ~/.curlrc, and HTTPS alone, redirects included (the archive is checked below all the same).
    curl --disable --proto '=https' --proto-redir '=https' --fail --location --retry 3 --connect-timeout 15 \
        --max-time 180 --output "$archive" \
        "https://github.com/SagerNet/sing-box/releases/download/v1.14.4/$asset.tar.gz"
fi

printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check -
tar -xzf "$archive" -C "$stage" "$asset/sing-box"
"$stage/$asset/sing-box" check -c "$base_dir/sing-box.json"
mkdir -p -- "$base_dir/bin"
mv -fT -- "$stage/$asset/sing-box" "$base_dir/bin/sing-box"
