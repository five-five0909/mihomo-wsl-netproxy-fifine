#!/usr/bin/env bash
# Shortcut for: bin/wsl-netproxy install
exec "$(dirname "$(readlink -f "$0")")/bin/wsl-netproxy" install "$@"
