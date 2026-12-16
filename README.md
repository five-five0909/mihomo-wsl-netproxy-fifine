# mihomo-wsl-netproxy

English | [简体中文](README.zh-CN.md)

Send the WSL traffic that **ignores proxy environment variables** (`ssh`, many CLIs, Docker containers) through a proxy running on Windows, **without enabling TUN mode on Windows**.

It runs a [mihomo](https://github.com/MetaCubeX/mihomo) TUN inside WSL and forwards captured traffic to an upstream SOCKS5 or HTTP port (Clash Verge, mihomo, v2rayN, ...).

```
programs honouring http_proxy/https_proxy ──────────────────► upstream proxy (Windows)
everything else ──► routing ──► wnp0 (mihomo TUN) ──► rules.list ──┬─ PROXY  ► upstream proxy
                                                                   ├─ DIRECT ► local network
                                                                   └─ REJECT ► blocked
loopback / LAN / private ranges ────────────────────────────► never enter the TUN
```

Environment variables win: programs configured with a proxy keep talking to it directly.

## Requirements

- WSL2 with systemd (`[boot] systemd=true` in `/etc/wsl.conf`)
- x86_64 or arm64
- Python 3.9+ (standard library), `ip`, `curl`, `flock`, `gzip`, `sha256sum`, `timeout`; Git for Git-specific checks
- a proxy running on Windows

`run -- git …` requires Git 2.31+. Migration supports `http.proxy`, URL-scoped `http.<URL>.proxy` and `remote.<name>.proxy`, not included files or `config.worktree`. Only one migration may be outstanding per user.

On pushes to `main` and PR updates, CI checks staged systemd units, GitHub HTTPS clone/fetch and linked worktree creation, loopback SSH with disposable keys, and npm/pip proxy conflicts. Container tests do not verify a real WSL restart.
The DNS watcher and health timer are started with the main service and stop with it. They do not order themselves after it, avoiding a systemd shutdown ordering cycle; the DNS guard checks that the service is active.

## Install

```bash
git clone https://github.com/five-five0909/mihomo-wsl-netproxy-fifine.git
cd mihomo-wsl-netproxy-fifine
sudo ./install.sh                          # upstream port 7897 by default
sudo ./install.sh --upstream auto:7890     # another port
```

The installer:

1. checks first and changes nothing if a check fails: upstream answers, no default-drop output firewall, no other TUN on `198.18.0.0/15`, `mihomo.service` not running;
2. downloads a pinned mihomo release from MetaCubeX and verifies its SHA-256;
3. enables startup with this WSL distro (not Windows login), starts the service and fetches a test URL; on failure it stops and disables the service.

The download uses your shell's proxy variables; `sudo` drops them, so use `sudo -E ./install.sh` if you need them.

## Commands

| Command | Purpose |
|---|---|
| `wsl-netproxy status` | service, upstream and DNS state |
| `wsl-netproxy doctor` | tunnel checks and proxy inventory; inactive service fails |
| `wsl-netproxy proxy inspect` | offline inventory in the target repository; add `--pid PID` or `--container NAME` here or to `doctor` for a specific target |
| `wsl-netproxy run -- git ls-remote origin HEAD` | check TUN before launching with a clean proxy environment; this example contacts the remote |
| `wsl-netproxy test` | fetch test URLs without proxy variables |
| `sudo wsl-netproxy stop` / `start` | run state |
| `sudo wsl-netproxy disable` / `enable` | autostart, applied immediately |
| `sudo wsl-netproxy apply` | apply edited settings, roll back on failure |
| `wsl-netproxy logs -f` | tunnel, DNS and health journal; supports `-b`, `-n COUNT`, `--since TIME`, `--errors` (journal priority warning or higher) |
| `wsl-netproxy env` | proxy variable exports: `eval "$(wsl-netproxy env)"` |
| `sudo wsl-netproxy uninstall [--purge]` | remove; `--purge` also deletes settings |

### Adopting the TUN

Run as the affected user, not via sudo. Inspect first, then try `run`. Only direct Git invocations receive Git-specific handling. Other application settings may still override the environment. Static hints, initial PID environments and local Docker socket metadata do not prove traffic coverage.

```bash
wsl-netproxy proxy migrate --dry-run
wsl-netproxy proxy migrate       # add --local to both steps to include shared repo config
wsl-netproxy proxy restore       # works offline; restore before uninstall if desired
```

Migration targets supported user Git proxy entries (empty disables proxying) and simple shell exports, preserving `NO_PROXY`. Keep sensitive backups under `${XDG_STATE_HOME:-$HOME/.local/state}/wsl-netproxy/` private. Restore stops on conflicts. Reopen shells and restart affected apps separately; existing processes and WSL-injected settings are unchanged.

For late Windows startup use `sudo ./install.sh --wait-upstream --mihomo-bin /path/to/mihomo` with a resolvable upstream address. Captured requests may fail until the proxy answers. A systemd timer checks approximately every 30s while active. It updates changed auto gateways in the applied config only, validates before restart and logs state transitions. Journal display masks URLs and common credential fields; raw logs may contain sensitive destinations.

`status` reports `STOPPED`, `DEGRADED`, `WAITING_UPSTREAM` or `TUN_UP`. The last checks a sample public route, DNS file and upstream handshake (HTTP uses CONNECT to www.gstatic.com:443). `run` and migration also require a successful proxy-free connectivity check. This is not a kill switch.

## Configuration

`/etc/wsl-netproxy/netproxy.conf` is parsed line by line and never executed.

| Key | Default | Notes |
|---|---|---|
| `UPSTREAM_TYPE` | `socks5` | `socks5` or `http` (no UDP over HTTP) |
| `UPSTREAM_HOST` | `auto` | `127.0.0.1` in mirrored mode, the Windows gateway in NAT mode |
| `UPSTREAM_PORT` | `7897` | |
| `UPSTREAM_UDP` | `true` | whether the upstream relays UDP |
| `PUBLIC_DNS` | `1.1.1.1`, `8.8.8.8` over TCP | queried through the upstream |
| `LAN_DNS` | `auto` | the resolver WSL generated; `none` disables |
| `LAN_DOMAINS` | `+.lan +.local +.internal` | |
| `EXCLUDE_CIDRS` | empty | extra ranges kept out of the TUN |
| `BLOCK_IPV6` | `true` | the TUN is IPv4 only |
| `LOG_LEVEL` | `warning` | `info` logs every captured connection |
| `VERIFY_URLS` | two 204 endpoints | checked after (re)start |

### Per-request rules

`/etc/wsl-netproxy/rules.list`, first match wins, unmatched traffic goes to the proxy:

```
DOMAIN-SUFFIX,example.com,DIRECT
DOMAIN-KEYWORD,telemetry,REJECT
IP-CIDR,203.0.113.0/24,REJECT
PROCESS-NAME,apt-get,DIRECT
```

Types: `DOMAIN`, `DOMAIN-SUFFIX`, `DOMAIN-KEYWORD`, `IP-CIDR`, `DST-PORT`, `PROCESS-NAME`. Actions: `PROXY`, `DIRECT`, `REJECT`.

Rules apply **only to traffic that enters the TUN**. To bring a program under them, run it without the proxy variables: `env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY command`.

## What it touches

- Files: `/usr/local/bin/wsl-netproxy`, `/usr/local/lib/wsl-netproxy/`, `/etc/wsl-netproxy/`, `/var/lib/wsl-netproxy/`, five systemd units.
- At run time: the `wnp0` interface, routing rules (including a fwmark rule at priority 8999), `/etc/resolv.conf` pointing at `198.18.0.2`, an unreachable route for public IPv6. All reverted on stop.
- Installation leaves proxy variables and `/etc/wsl.conf` alone. Only explicit migration edits user files. No LAN listener or mihomo controller is enabled.

## Limitations

- **Not a kill switch.** While the service is stopped, crashed or restarting, traffic leaves directly.
- **If the upstream proxy exits, captured internet access fails.** `sudo wsl-netproxy stop` restores direct access (programs with proxy variables still point at the proxy).
- **Public `ping` fails**: SOCKS/HTTP proxies carry no ICMP. Test with `curl`.
- **Private ranges are not proxied.**
- **Running Docker containers** keep their old DNS when the service starts or stops; restart them.
- **Do not combine with Windows TUN mode**; the address ranges can collide.
- What happens to `PROXY` traffic afterwards is decided by the Windows proxy's own rules.

## Troubleshooting

| Symptom | Check |
|---|---|
| Everything times out in WSL, Windows is fine | `sudo nft list ruleset`, look for `hook output ... policy drop`. Read the whole output; such tables often sit after Docker's |
| Stopping one service also stopped another | `systemctl list-dependencies --reverse NAME` |
| Names resolve around the proxy | `/etc/resolv.conf` should point at `198.18.0.2`; `systemctl status wsl-netproxy-dns.path` |
| Names resolve to odd `127.x` addresses | usually Windows software rewriting DNS; while running, public names are resolved through the upstream |

## Testing status

```bash
tests/unit.sh                           # no root, no network changes
tests/e2e-docker.sh /path/to/mihomo     # needs Docker and /dev/net/tun
```

- Covered: rendering and input validation, DNS take-over and restore, TUN routing in a container, DNS hijacking, proxied requests, `DIRECT` (no loop), `REJECT`, `PROCESS-NAME`, install/apply/rollback/uninstall.
- The install test uses a **stub `systemctl`**; the units were only checked with `systemd-analyze verify`.
- The same design was deployed by hand on a mirrored-mode WSL with Clash Verge, including autostart after a distro restart. **The installer itself has not yet been run on a real WSL.**
- Unverified: NAT networking mode, arm64, autostart after `wsl --shutdown`.

## License

MIT. mihomo is GPL-3.0; this repository does not redistribute it and downloads it from the official releases at install time.
