#!/usr/bin/env bash
# Runs inside the client container; see e2e-docker.sh.
set -euo pipefail
export WNP_ETC=/tmp/etc WNP_STATE=/tmp/state WNP_RESOLV=/tmp/resolv.conf WNP_WSL_RESOLV=/tmp/wsl-resolv.conf
mkdir -p "$WNP_ETC" "$WNP_STATE"
echo 'nameserver 1.1.1.1' >"$WNP_WSL_RESOLV"; ln -s "$WNP_WSL_RESOLV" "$WNP_RESOLV"
cat >"$WNP_ETC/netproxy.conf" <<C
UPSTREAM_HOST=$UPIP
UPSTREAM_PORT=7897
LOG_LEVEL=info
C
printf 'PROCESS-NAME,wnpblocked,REJECT\nDOMAIN,www.iana.org,DIRECT\nDOMAIN,example.org,REJECT\n' >"$WNP_ETC/rules.list"
cp "$(command -v curl)" /tmp/wnpblocked
fail() { echo "FAIL $*"; tail -20 /tmp/mihomo.log; exit 1; }
code() { curl -s -o /dev/null -m 20 -w '%{http_code}' "$1" || true; }

/src/bin/wsl-netproxy render >/tmp/config.yaml
/src/lib/hook.sh pre
/mihomo -d "$WNP_STATE" -f /tmp/config.yaml >/tmp/mihomo.log 2>&1 &
pid=$!
/src/lib/hook.sh on
ip route get 93.184.216.34 | grep -q wnp0 || fail "public traffic is not routed into the TUN"
ip route get "$UPIP" | grep -q wnp0 && fail "upstream address was routed into the TUN"
echo "ok   routing"
getent ahostsv4 example.com | grep -q '^198\.18\.' || fail "DNS not answered with fake-ip"
echo "ok   DNS captured"
[[ $(code http://example.com) =~ ^[23] ]] || fail "proxied request"
echo "ok   request through upstream"
[[ $(code http://www.iana.org) =~ ^[23] ]] || fail "DIRECT rule (loop?)"
echo "ok   DIRECT rule without loop"
[ "$(code http://example.org)" = 000 ] || fail "REJECT rule did not block"
echo "ok   REJECT rule"
[ "$(/tmp/wnpblocked -s -o /dev/null -m 20 -w '%{http_code}' http://example.com || true)" = 000 ] || fail "PROCESS-NAME rule did not block"
echo "ok   PROCESS-NAME rule"
kill "$pid"; wait "$pid" 2>/dev/null || true
/src/lib/hook.sh off
ip rule | grep -q '^8999:' && fail "mark rule left behind"
[ "$(readlink "$WNP_RESOLV")" = "$WNP_WSL_RESOLV" ] || fail "resolv.conf not restored"
echo "ok   cleanup"
