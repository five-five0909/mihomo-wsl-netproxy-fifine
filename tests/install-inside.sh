#!/usr/bin/env bash
# Install / apply / rollback / uninstall inside a throw-away container, with a stub systemctl.
# systemd itself is NOT exercised here.
set -euo pipefail
fail() { echo "FAIL $*"; exit 1; }
mkdir -p /run/systemd/system /tmp/fake
printf '#!/bin/sh\necho "$@" >>/tmp/systemctl.log\nexit 0\n' >/tmp/fake/systemctl
printf '#!/bin/sh\nexit 1\n' >/tmp/fake/journalctl
# mihomo.service must look inactive during preflight
sed -i '2i case "$*" in *"is-active --quiet mihomo.service"*) exit 3 ;; esac' /tmp/fake/systemctl
chmod +x /tmp/fake/*
export PATH="/tmp/fake:$PATH"

if /src/install.sh --upstream "$UPIP:1" >/tmp/out 2>&1; then fail "installed with a dead upstream"; fi
[ ! -e /etc/wsl-netproxy ] || fail "failed preflight left files behind"
echo "ok   preflight stops without changes"

args=(--upstream "$UPIP:7897")
[ -z "${MIHOMO_BIN:-}" ] || args+=(--mihomo-bin "$MIHOMO_BIN")
if [ -n "${MIHOMO_BIN:-}" ]; then
  /src/install.sh --upstream "$UPIP:1" --wait-upstream --mihomo-bin "$MIHOMO_BIN" >/tmp/out 2>&1 || fail 'late upstream'
  grep -q WAITING_UPSTREAM /tmp/out || fail 'late upstream reported ready'
fi
/src/install.sh "${args[@]}" >/tmp/out 2>&1 || { cat /tmp/out; fail install; }
echo '# retained user rules' >>/etc/wsl-netproxy/rules.list
/src/install.sh "${args[@]}" >/tmp/out 2>&1 || { cat /tmp/out; fail upgrade; }
grep -qx '# retained user rules' /etc/wsl-netproxy/rules.list || fail 'upgrade lost rules'
for f in /usr/local/bin/wsl-netproxy /usr/local/lib/wsl-netproxy/hook.sh /usr/local/lib/wsl-netproxy/mihomo \
  /usr/local/lib/wsl-netproxy/{inspect_proxy,proxy}.py /etc/systemd/system/wsl-netproxy-health.{timer,service} \
  /etc/wsl-netproxy/config.yaml /etc/systemd/system/wsl-netproxy.service /etc/systemd/system/wsl-netproxy-dns.path; do
  [ -e "$f" ] || fail "missing $f"
done
grep -q "server: $UPIP, port: 7897" /etc/wsl-netproxy/config.yaml || fail "upstream not written"
grep -q 'enable wsl-netproxy.service' /tmp/systemctl.log || fail "not enabled"
echo "ok   install"

wsl-netproxy status >/dev/null || fail status
wsl-netproxy proxy inspect >/dev/null || fail inspect
wsl-netproxy proxy migrate --dry-run >/dev/null || fail preview
wsl-netproxy env | grep -q "http://$UPIP:7897" || fail env
echo 'DOMAIN,example.org,REJECT' >>/etc/wsl-netproxy/rules.list
wsl-netproxy apply >/tmp/out 2>&1 || { cat /tmp/out; fail apply; }
grep -q 'example.org,REJECT' /etc/wsl-netproxy/config.yaml || fail "rule not applied"
echo "ok   status, env, apply"

cp /etc/wsl-netproxy/config.yaml /tmp/before
echo 'VERIFY_URLS="http://127.0.0.1:1/"' >>/etc/wsl-netproxy/netproxy.conf
echo 'DOMAIN,example.net,REJECT' >>/etc/wsl-netproxy/rules.list
if wsl-netproxy apply >/tmp/out 2>&1; then fail "apply succeeded although verification fails"; fi
cmp -s /tmp/before /etc/wsl-netproxy/config.yaml || fail "config not rolled back"
echo "ok   apply rolls back"

wsl-netproxy uninstall >/dev/null
[ ! -e /usr/local/bin/wsl-netproxy ] && [ -f /etc/wsl-netproxy/netproxy.conf ] || fail uninstall
[ ! -e /etc/systemd/system/wsl-netproxy-health.timer ] || fail 'timer left installed'
/src/bin/wsl-netproxy uninstall --purge >/dev/null
[ ! -e /etc/wsl-netproxy ] || fail purge
echo "ok   uninstall and purge"
