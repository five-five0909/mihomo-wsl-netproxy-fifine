#!/usr/bin/env bash
# Isolated service, routing and journal responses. No host network mutations.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
export WNP_ETC="$tmp/etc" WNP_STATE="$tmp/state" WNP_RESOLV="$tmp/resolv.conf" HOME="$tmp/home"
mkdir -p "$WNP_ETC" "$WNP_STATE" "$HOME" "$tmp/bin"
export PATH="$tmp/bin:$PATH"
cat >"$tmp/bin/systemctl" <<'SH'
#!/bin/sh
case $1 in
  is-active) test ! -f "$HOME/stopped" ;;
  --no-block) echo "$*" >>"$HOME/restarts" ;;
esac
SH
cat >"$tmp/bin/ip" <<'SH'
#!/bin/sh
case "$*" in
  '-4 route get '*) echo "1.1.1.1 dev ${TEST_DEV:-wnp0}" ;;
  '-4 route show default') echo 'default via 192.168.5.1 dev eth0' ;;
esac
SH
cat >"$tmp/bin/journalctl" <<'SH'
#!/bin/sh
echo 'upstream http://user:hunter2@example.com/path'
echo 'Authorization: Bearer hunter2'
echo 'DNS restored'
SH
printf '#!/bin/sh\necho nat\n' >"$tmp/bin/wslinfo"
printf '#!/bin/sh\necho 204\n' >"$tmp/bin/curl"
printf '#!/bin/sh\ntest ! -f "$HOME/down"\n' >"$tmp/bin/timeout"
printf '#!/bin/sh\necho 0\n' >"$tmp/bin/id"
chmod +x "$tmp/bin/"*
export WNP_MIHOMO="$tmp/bin/timeout"
cli=bin/wsl-netproxy
printf 'UPSTREAM_HOST=auto\nUPSTREAM_TYPE=http\n' >"$WNP_ETC/netproxy.conf"
printf '# managed by wsl-netproxy\nnameserver 198.18.0.2\n' >"$WNP_RESOLV"
"$cli" render >"$WNP_ETC/config.yaml"
touch "$HOME/stopped"
if "$cli" run -- touch "$HOME/ran" 2>/dev/null || [ -e "$HOME/ran" ]; then exit 1; fi
rm "$HOME/stopped"
if TEST_DEV=eth0 "$cli" proxy migrate 2>/dev/null; then exit 1; fi
touch "$HOME/down"
[[ $("$cli" health) == *WAITING_UPSTREAM* ]]
[[ -z $("$cli" health) ]]
rm "$HOME/down"
[[ $("$cli" health) == *TUN_UP* ]]
HTTP_PROXY=http://127.0.0.1:7897 "$cli" run -- sh -c 'test -z "${HTTP_PROXY:-}"' 2>/dev/null
sed -i 's/server: 192.168.5.1,/server: 192.168.1.1,/' "$WNP_ETC/config.yaml"
echo 'DOMAIN,pending.invalid,REJECT' >"$WNP_ETC/rules.list"
"$cli" health
grep -qF 'server: 192.168.5.1,' "$WNP_ETC/config.yaml"
! grep -qF pending.invalid "$WNP_ETC/config.yaml" || exit 1
grep -q 'try-restart wsl-netproxy.service' "$HOME/restarts"
out=$("$cli" logs -b --errors -n 10 --since yesterday)
[[ $out == *'DNS restored'* && $out != *hunter2* ]]
echo 'ok   CLI gates, upstream recovery, applied gateway and log redaction'
