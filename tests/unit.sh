#!/usr/bin/env bash
# No root and no network changes: config rendering, validation and the DNS take-over logic.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
pass() { echo "ok   $*"; }
fail() { echo "FAIL $*" >&2; exit 1; }

for f in bin/wsl-netproxy lib/*.sh install.sh tests/*.sh; do bash -n "$f" || fail "syntax $f"; done
pass "syntax"

export WNP_ETC="$tmp/etc" WNP_STATE="$tmp/state" WNP_RESOLV="$tmp/resolv.conf" WNP_WSL_RESOLV="$tmp/wsl-resolv.conf"
mkdir -p "$WNP_ETC" "$WNP_STATE"
echo 'nameserver 10.255.255.254' >"$WNP_WSL_RESOLV"
ln -s "$WNP_WSL_RESOLV" "$WNP_RESOLV"
cp config/netproxy.conf "$WNP_ETC/"
sed -i 's/^UPSTREAM_HOST=.*/UPSTREAM_HOST=127.0.0.1/' "$WNP_ETC/netproxy.conf"
printf 'DOMAIN-SUFFIX,example.com,DIRECT\nIP-CIDR,203.0.113.0/24,REJECT\nPROCESS-NAME,curl,PROXY # c\n' >"$WNP_ETC/rules.list"

out=$(bin/wsl-netproxy render)
for want in 'server: 127.0.0.1, port: 7897, udp: true' 'routing-mark: 28272' 'find-process-mode: always' \
  '- DOMAIN-SUFFIX,example.com,DIRECT' '- IP-CIDR,203.0.113.0/24,REJECT,no-resolve' \
  '- PROCESS-NAME,curl,upstream' '- MATCH,upstream' '"tcp://1.1.1.1:53#upstream"' '"+.lan": 10.255.255.254'; do
  grep -qF -- "$want" <<<"$out" || fail "render lacks: $want"
done
pass "render"
if [ -n "${WNP_MIHOMO:-}" ]; then
  echo "$out" >"$tmp/config.yaml"
  "$WNP_MIHOMO" -t -d "$tmp/state" -f "$tmp/config.yaml" >/dev/null || fail "mihomo -t"
  pass "mihomo accepts the config"
fi

reject() { # settings or rules that must not render
  if bin/wsl-netproxy render >/dev/null 2>&1; then fail "accepted bad input: $1"; fi
}
cp "$WNP_ETC/netproxy.conf" "$tmp/good.conf"
for bad in 'UPSTREAM_PORT=70000' 'UPSTREAM_HOST=a,b' 'UPSTREAM_TYPE=socks4' 'EXCLUDE_CIDRS="x"' 'PUBLIC_DNS="1.1.1.1"'; do
  cp "$tmp/good.conf" "$WNP_ETC/netproxy.conf"; echo "$bad" >>"$WNP_ETC/netproxy.conf"; reject "$bad"
done
cp "$tmp/good.conf" "$WNP_ETC/netproxy.conf"
for bad in 'GEOIP,cn,DIRECT' 'DOMAIN,a.com,NOPE' 'DOMAIN,a"b,DIRECT'; do
  echo "$bad" >"$WNP_ETC/rules.list"; reject "$bad"
done
: >"$WNP_ETC/rules.list"
echo 'LOG_LEVEL=$(touch '"$tmp"'/pwned)' >>"$WNP_ETC/netproxy.conf"; reject "command substitution"
[ ! -e "$tmp/pwned" ] || fail "config file was executed"
pass "invalid input rejected, config never executed"

# DNS take-over: "off" must restore the original symlink, also after repeated rewrites.
# shellcheck disable=SC1091
. lib/common.sh
fakebin="$tmp/bin"; mkdir -p "$fakebin"
printf '#!/bin/sh\ncase "$*" in *"addr show"*) echo inet ;; *"rule del"*) exit 1 ;; esac\nexit 0\n' >"$fakebin/ip"
printf '#!/bin/sh\nexit 0\n' >"$fakebin/systemctl"
chmod +x "$fakebin"/*
hook() { PATH="$fakebin:$PATH" bash lib/hook.sh "$1"; }
hook on;  resolv_is_ours || fail "on did not take over DNS"
hook on;  [ -L "$WNP_STATE/resolv.orig" ] || fail "second 'on' overwrote the saved original"
for _ in 1 2 3 4 5 6 7 8; do ln -sfn "$WNP_WSL_RESOLV" "$WNP_RESOLV"; hook guard; resolv_is_ours || fail "guard"; done
hook off; [ "$(readlink "$WNP_RESOLV")" = "$WNP_WSL_RESOLV" ] || fail "off did not restore the symlink"
[ "$(cat "$WNP_WSL_RESOLV")" = 'nameserver 10.255.255.254' ] || fail "the WSL resolv.conf was modified"
rm "$WNP_RESOLV"; echo 'nameserver 9.9.9.9' >"$WNP_RESOLV"
hook off; grep -q 9.9.9.9 "$WNP_RESOLV" || fail "off clobbered a file it does not own"
hook on; hook off; grep -q 9.9.9.9 "$WNP_RESOLV" || fail "off did not restore a regular file"
pass "DNS take-over and restore"
python3 -I tests/inspect_proxy.py
python3 -I tests/proxy.py
bash tests/cli.sh
echo "all unit tests passed"
