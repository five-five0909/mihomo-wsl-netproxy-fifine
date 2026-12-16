#!/usr/bin/env bash
# Data-plane test in two throw-away containers (needs Docker and /dev/net/tun):
#   upstream: plain mihomo proxy      client: wsl-netproxy's rendered config + hook
# Usage: tests/e2e-docker.sh /path/to/linux/mihomo
set -euo pipefail
cd "$(dirname "$0")/.."
mihomo=$(readlink -f "${1:?usage: tests/e2e-docker.sh /path/to/mihomo}")
img=wsl-netproxy-e2e
up=wnp-e2e-upstream
tmp=$(mktemp -d)
cleanup() { docker rm -f "$up" >/dev/null 2>&1 || true; rm -rf "$tmp"; }
trap cleanup EXIT

docker build -q -t "$img" -f tests/e2e.Dockerfile tests >/dev/null
printf 'mixed-port: 7897\nallow-lan: true\nbind-address: "*"\nmode: rule\nlog-level: info\nrules:\n  - MATCH,DIRECT\n' >"$tmp/up.yaml"
docker run -d --name "$up" -v "$mihomo:/mihomo:ro" -v "$tmp/up.yaml:/up.yaml:ro" "$img" \
  /mihomo -d /tmp -f /up.yaml >/dev/null
upip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$up")

echo "== shellcheck"
docker run --rm -v "$PWD:/src:ro" -w /src "$img" shellcheck -x -S warning bin/wsl-netproxy lib/common.sh lib/hook.sh install.sh
echo "== unit tests"
docker run --rm -v "$PWD:/src:ro" -v "$mihomo:/mihomo:ro" -e WNP_MIHOMO=/mihomo "$img" bash /src/tests/unit.sh
echo "== data plane"
docker run --rm --cap-add NET_ADMIN --device /dev/net/tun --dns 198.18.0.2 \
  -v "$PWD:/src:ro" -v "$mihomo:/mihomo:ro" -e UPIP="$upip" "$img" bash /src/tests/e2e-inside.sh | tee "$tmp/client.log"
echo "== install path (stub systemctl)"
docker run --rm --device /dev/net/tun -v "$PWD:/src:ro" -v "$mihomo:/mihomo:ro" \
  -e UPIP="$upip" -e MIHOMO_BIN=/mihomo "$img" bash /src/tests/install-inside.sh
sleep 1
docker logs "$up" >"$tmp/up.log" 2>&1
grep -q -- '--> example.com:80' "$tmp/up.log" || { echo "FAIL proxied request did not reach the upstream"; exit 1; }
grep -q -- '--> github.com:443' "$tmp/up.log" || { echo 'FAIL Git HTTPS missed the upstream'; exit 1; }
grep -q -- '--> www.iana.org:80' "$tmp/up.log" && { echo "FAIL DIRECT request went through the upstream"; exit 1; }
echo "ok   upstream saw the proxied request and not the DIRECT one"
echo "all e2e tests passed"
