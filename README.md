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
- `ip`, `curl`, `flock`, `gzip`, `sha256sum`
- a proxy running on Windows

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
3. starts the service and fetches a test URL; on failure it stops and disables the service.

The download uses your shell's proxy variables; `sudo` drops them, so use `sudo -E ./install.sh` if you need them.

## Commands

| Command | Purpose |
|---|---|
| `wsl-netproxy status` | service, upstream and DNS state |
| `wsl-netproxy doctor` | diagnose common problems |
| `wsl-netproxy test` | fetch test URLs without proxy variables |
| `sudo wsl-netproxy stop` / `start` | run state |
| `sudo wsl-netproxy disable` / `enable` | autostart, applied immediately |
| `sudo wsl-netproxy apply` | apply edited settings, roll back on failure |
| `wsl-netproxy logs -f` | service log |
| `wsl-netproxy env` | proxy variable exports: `eval "$(wsl-netproxy env)"` |
| `sudo wsl-netproxy uninstall [--purge]` | remove; `--purge` also deletes settings |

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

- Files: `/usr/local/bin/wsl-netproxy`, `/usr/local/lib/wsl-netproxy/`, `/etc/wsl-netproxy/`, `/var/lib/wsl-netproxy/`, three systemd units.
- At run time: the `wnp0` interface, routing rules (including a fwmark rule at priority 8999), `/etc/resolv.conf` pointing at `198.18.0.2`, an unreachable route for public IPv6. All reverted on stop.
- It does not edit proxy variables or `/etc/wsl.conf`, exposes no port to the LAN and leaves the mihomo controller disabled.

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
