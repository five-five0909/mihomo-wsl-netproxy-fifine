#!/usr/bin/env bash
# Host-side settings that follow wsl-netproxy.service.
#   pre   : route mihomo's own (marked) sockets around the TUN, so DIRECT rules cannot loop
#   on    : wait for the TUN, point DNS into it, optionally block public IPv6
#   guard : re-apply DNS if WSL rewrote resolv.conf while the service is running
#   off   : undo all of the above
set -euo pipefail
here=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
# shellcheck source=lib/common.sh
. "$here/common.sh"

mkdir -p "$WNP_STATE"
# Serialise actions so a late "guard" cannot rewrite DNS after "off" restored it.
exec 9>"$WNP_STATE/hook.lock"
flock -w 30 9 || die "hook lock timeout"

block_ipv6() {
  ! grep -qE "^[[:space:]]*BLOCK_IPV6=[\"']?false" "$WNP_ETC/netproxy.conf" 2>/dev/null
}

set_dns() {
  resolv_is_ours && return 0
  # keep whatever was there (symlink or file) so "off" can put it back
  if [ -e "$WNP_RESOLV" ] || [ -L "$WNP_RESOLV" ]; then
    rm -f "$WNP_STATE/resolv.orig"
    cp -P "$WNP_RESOLV" "$WNP_STATE/resolv.orig"
  fi
  local tmp
  tmp=$(mktemp "$(dirname "$WNP_RESOLV")/.resolv.XXXXXX")
  if printf '%s\nnameserver %s\n' "$WNP_MARKER" "$WNP_DNS_ADDR" >"$tmp" &&
     chmod 644 "$tmp" && mv -f "$tmp" "$WNP_RESOLV"; then
    return 0
  fi
  rm -f "$tmp"
  return 1
}

restore_dns() {
  # leave the file alone if somebody else already replaced it
  resolv_is_ours || return 0
  rm -f "$WNP_RESOLV"
  if [ -e "$WNP_STATE/resolv.orig" ] || [ -L "$WNP_STATE/resolv.orig" ]; then
    cp -P "$WNP_STATE/resolv.orig" "$WNP_RESOLV"
  else
    ln -s "$WNP_WSL_RESOLV" "$WNP_RESOLV"
  fi
}

del_mark_rule() {
  while ip rule del pref "$WNP_RULE_PREF" fwmark "$WNP_MARK" lookup main 2>/dev/null; do :; done
}

case "${1:-}" in
  pre)
    del_mark_rule
    ip rule add pref "$WNP_RULE_PREF" fwmark "$WNP_MARK" lookup main
    ;;
  on)
    for _ in $(seq 1 30); do
      ip -4 addr show "$WNP_TUN" 2>/dev/null | grep -q inet && break
      sleep 0.5
    done
    ip -4 addr show "$WNP_TUN" 2>/dev/null | grep -q inet || die "$WNP_TUN did not appear"
    set_dns || die "could not write $WNP_RESOLV"
    if block_ipv6; then
      ip -6 route replace unreachable 2000::/3 metric 1 || warn "public IPv6 not blocked"
    fi
    ;;
  guard)
    systemctl is-active --quiet "$WNP_SERVICE" || exit 0
    set_dns
    ;;
  off)
    restore_dns
    ip -6 route del unreachable 2000::/3 metric 1 2>/dev/null || true
    del_mark_rule
    ;;
  *)
    die "usage: $0 pre|on|guard|off"
    ;;
esac
