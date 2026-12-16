#!/usr/bin/env bash
# Run only in the disposable TUN client. Never use host SSH keys or Git credentials.
set -euo pipefail
export HOME=/tmp/wnp-git GIT_TERMINAL_PROMPT=0 GIT_CONFIG_NOSYSTEM=1
mkdir -m 700 "$HOME"
cd "$HOME"
cli=/src/bin/wsl-netproxy
url=https://github.com/five-five0909/mihomo-wsl-netproxy-fifine.git
export HTTPS_PROXY=http://127.0.0.1:1
git config --global http.proxy "$HTTPS_PROXY"
git config --global http.https://github.com/.proxy "$HTTPS_PROXY"
if git ls-remote "$url" HEAD 2>/dev/null; then echo 'dead proxy unexpectedly worked'; exit 1; fi
"$cli" run -- git ls-remote --exit-code "$url" HEAD
"$cli" run -- git clone --depth=1 "$url" repo
git -C repo config remote.origin.proxy "$HTTPS_PROXY"
"$cli" run -- git -C repo fetch --depth=1 origin main
git -C repo worktree add -b provision ../linked FETCH_HEAD
test "$(git -C linked rev-parse HEAD)" = "$(git -C repo rev-parse FETCH_HEAD)"
test "$(git -C repo config remote.origin.proxy)" = "$HTTPS_PROXY"
echo 'ok   HTTPS clone, fetch and linked worktree with conflicting proxy settings'

# Use a loopback-only server and pinned, ephemeral keys to exercise SSH transport.
# StrictModes checks every ancestor of authorized_keys; /tmp is world writable.
mkdir -p -m 700 /run/sshd /root/.ssh
ssh-keygen -q -t ed25519 -N '' -f host
ssh-keygen -q -t ed25519 -N '' -f client
install -m 600 client.pub /root/.ssh/wnp_authorized_keys
printf '[127.0.0.1]:2222 %s\n' "$(cat host.pub)" >known_hosts
/usr/sbin/sshd -f /dev/null -h "$HOME/host" -p 2222 -o ListenAddress=127.0.0.1 \
  -o PidFile="$HOME/pid" -o AuthorizedKeysFile=/root/.ssh/wnp_authorized_keys -o UsePAM=yes \
  -o AuthenticationMethods=publickey -o PermitRootLogin=prohibit-password
trap 'kill "$(cat "$HOME/pid")"' EXIT
export GIT_SSH_COMMAND="ssh -F /dev/null -i $HOME/client -o BatchMode=yes -o IdentitiesOnly=yes -o UserKnownHostsFile=$HOME/known_hosts -o StrictHostKeyChecking=yes"
remote="ssh://root@127.0.0.1:2222$HOME/repo"
ref=$("$cli" run -- git ls-remote --exit-code "$remote" HEAD)
test "${ref%%[[:space:]]*}" = "$(git -C repo rev-parse HEAD)"
echo 'ok   isolated SSH remote with pinned key'

printf 'https-proxy=%s\n' "$HTTPS_PROXY" >.npmrc
mkdir -p .config/pip
printf '[global]\nproxy = %s\n' "$HTTPS_PROXY" >.config/pip/pip.conf
test "$(npm config get https-proxy)" = "$HTTPS_PROXY"
test "$(python3 -m pip config get global.proxy)" = "$HTTPS_PROXY"
report=$("$cli" proxy inspect)
[[ $report == *'WARN    npm / pnpm'* && $report == *'WARN    pip (pip.conf)'* ]]
echo 'ok   npm and pip detect persistent proxy settings'
