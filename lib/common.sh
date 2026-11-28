# shellcheck shell=bash
# Constants and helpers shared by the CLI and the systemd hook.
# Paths can be overridden through the environment (used by the tests).
# shellcheck disable=SC2034
WNP_ETC=${WNP_ETC:-/etc/wsl-netproxy}
WNP_LIB=${WNP_LIB:-/usr/local/lib/wsl-netproxy}
WNP_STATE=${WNP_STATE:-/var/lib/wsl-netproxy}
WNP_BIN=${WNP_BIN:-/usr/local/bin/wsl-netproxy}
WNP_UNIT_DIR=${WNP_UNIT_DIR:-/etc/systemd/system}
WNP_RESOLV=${WNP_RESOLV:-/etc/resolv.conf}
WNP_WSL_RESOLV=${WNP_WSL_RESOLV:-/mnt/wsl/resolv.conf}

WNP_SERVICE=wsl-netproxy.service
WNP_TUN=wnp0
WNP_FAKE_RANGE=198.18.0.1/16
WNP_DNS_ADDR=198.18.0.2
WNP_MARK=28272          # SO_MARK on mihomo's own sockets
WNP_RULE_PREF=8999      # just before the rules mihomo's auto-route adds (9000+)
WNP_MARKER='# managed by wsl-netproxy'

die()  { printf 'error: %s\n' "$*" >&2; exit 1; }
warn() { printf 'warning: %s\n' "$*" >&2; }

# True when resolv.conf is the file we wrote ourselves.
resolv_is_ours() {
  [ ! -L "$WNP_RESOLV" ] && grep -qxF "$WNP_MARKER" "$WNP_RESOLV" 2>/dev/null
}
