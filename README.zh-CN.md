# mihomo-wsl-netproxy

[English](README.md) | 简体中文

让 WSL 里**不读代理环境变量**的程序（`ssh`、很多 CLI、Docker 容器等）也走 Windows 上的代理，**不需要打开 Windows 的 TUN 模式**。

做法：在 WSL 里运行 [mihomo](https://github.com/MetaCubeX/mihomo) 的 TUN，接管出网流量，转给上游代理（Clash Verge、mihomo、v2rayN 等的 SOCKS5 或 HTTP 端口）。

```
读 http_proxy/https_proxy 的程序 ───────────────────────────► 上游代理 (Windows)
其他程序 ──► 路由表 ──► wnp0 (WSL 内的 mihomo TUN) ──► rules.list ──┬─ PROXY  ► 上游代理
                                                                    ├─ DIRECT ► 本地网络
                                                                    └─ REJECT ► 拦截
本机 / 局域网 / 内网网段 ─────────────────────────────────────► 不进 TUN
```

环境变量优先：已经配置了代理变量的程序照旧直接连上游，本项目只处理剩下的流量。

## 要求

- WSL2，已启用 systemd（`/etc/wsl.conf` 里 `[boot] systemd=true`）
- x86_64 或 arm64
- Python 3.9+（标准库）、`ip`、`curl`、`flock`、`gzip`、`sha256sum`、`timeout`；Git 专项检查需要 Git
- Windows 上有一个正在运行的代理

`run -- git …` 需要 Git 2.31+。Git 代理迁移支持 `http.proxy`、按 URL 的 `http.<URL>.proxy` 和 `remote.<name>.proxy`。不改 include 文件或 `config.worktree`；同一用户只保留一笔待恢复的迁移。

推送到 `main` 或创建、更新 PR 时，GitHub Actions 在临时目录校验 systemd 单元，在隔离容器内验证 GitHub HTTPS 克隆、拉取、创建 worktree、回环 SSH 传输和 npm/pip 代理冲突。SSH 使用临时密钥，不访问个人仓库。该流程不验证真实 WSL 重启。
DNS 监听器和健康定时器由主服务启动，并跟随主服务停止；它们不等待主服务启动，以避免 systemd 在关闭系统时形成排序环。DNS 守护只在主服务活动时处理变更。

## 安装

```bash
git clone https://github.com/five-five0909/mihomo-wsl-netproxy-fifine.git
cd mihomo-wsl-netproxy-fifine
sudo ./install.sh                          # 默认上游端口 7897
sudo ./install.sh --upstream auto:7890     # 指定端口
```

安装脚本会：

1. 先做检查，任何一项不过就停下，不改动系统：上游是否可用、有没有“默认丢弃出站”的防火墙、有没有另一个 TUN 占用 `198.18.0.0/15`、`mihomo.service` 是否在运行。
2. 从 MetaCubeX 官方发布页下载固定版本的 mihomo，核对 SHA-256。
3. 默认启用 systemd 自启并立即启动、实测访问；实测失败会停掉并取消自启。自启指**启动这个 WSL 发行版**，不会创建 Windows 计划任务。

下载 mihomo 时会使用当前 shell 的代理变量。`sudo` 默认会清掉它们，需要时用 `sudo -E ./install.sh`。

## 使用

| 命令 | 作用 |
|---|---|
| `wsl-netproxy status` | 服务、上游、DNS 状态 |
| `wsl-netproxy doctor` | 检查网络、应用代理、可见的 T3 Code 和 dockerd；服务未运行返回非零 |
| `wsl-netproxy proxy inspect` | 在目标仓库以实际用户离线查看配置，不发起 Git 网络请求 |
| `wsl-netproxy doctor --pid PID` / `--container NAME` | 指定进程或本地 Docker 容器；离线检查也可给 `proxy inspect` 加同一参数 |
| `wsl-netproxy run -- git ls-remote origin HEAD` | 通过 TUN 就绪检查后只对本次命令清理代理环境；这里的 Git 示例会访问远程 |
| `wsl-netproxy test` | 不带代理变量访问测试网址 |
| `sudo wsl-netproxy stop` / `start` | 临时停止或启动 |
| `sudo wsl-netproxy disable` / `enable` | 关闭或开启开机自启（立即生效） |
| `sudo wsl-netproxy apply` | 修改配置后应用；失败自动回滚 |
| `wsl-netproxy logs -b -n 100` / `logs -f` | 汇总 mihomo、DNS 和健康检查日志；可加 `--since '10 min ago'`、`--errors`（journal 警告及以上） |
| `wsl-netproxy env` | 输出代理环境变量，可 `eval "$(wsl-netproxy env)"` |
| `sudo wsl-netproxy uninstall [--purge]` | 卸载；`--purge` 同时删除配置 |

### 将已有代理迁到 TUN

在目标仓库以实际用户运行，**不要用 sudo 迁移其他用户的配置**。先看 `doctor`，再试 `run`。`run` 不修改父进程或文件；只有直接调用 Git 时才针对 Git 配置做临时处理。子进程自己的配置、SSH 跳板和容器网络仍需核对。

```bash
wsl-netproxy proxy migrate --dry-run    # 预览，不写入
wsl-netproxy proxy migrate              # 确认后执行；两步均可加 --local 同时处理当前仓库
wsl-netproxy proxy restore              # 即使服务停了也能恢复；卸载前按需执行
```

迁移只处理支持的用户 Git 代理与简单 shell 代理导出，保留 `NO_PROXY`。Git 的空代理值用于禁用显式代理。`--local` 会影响共享该仓库配置的工作树。备份含敏感信息，位于 `${XDG_STATE_HOME:-$HOME/.local/state}/wsl-netproxy/`，不要分享。恢复遇到文件冲突会停止。重新打开终端、按需重启原应用后再检查；已有进程和 WSL 自动注入的变量不会随文件修改消失。

### 启动、恢复和日志

- 安装时 Windows 代理尚未启动，可显式用 `sudo ./install.sh --wait-upstream --mihomo-bin /path/to/mihomo`。此时仍需有效的上游地址；等待期间已接管的公网请求可能失败。默认安装仍要求上游可用。
- 服务运行时，systemd 定时器每约 30 秒检查一次。上游恢复后新连接可重新使用它；自动网关变化时只替换已应用配置的地址，校验通过再重启，不会提前应用正在编辑的规则。停止服务也停止定时器。
- `status` 区分 `STOPPED`、`WAITING_UPSTREAM`、`DEGRADED` 和 `TUN_UP`。最后一项只确认公网样本路由、DNS 文件和上游握手（HTTP 检查向 `www.gstatic.com:443` 发 CONNECT），不保证所有目标可达。`run` 和正式迁移还要求无显式代理的测试访问成功。不是防泄漏开关。
- 日志由 journald 管理，健康状态只在变化时输出。命令显示时遮盖 URL 和常见凭据字段，原始日志仍可能含目标地址等敏感信息。应用静态配置仅为线索，`--pid` 只看初始环境，`--container` 只查本地 Unix 套接字，不代表已验证真实流量。

## 配置

`/etc/wsl-netproxy/netproxy.conf`（逐行解析，不会当脚本执行）：

| 键 | 默认 | 说明 |
|---|---|---|
| `UPSTREAM_TYPE` | `socks5` | `socks5` 或 `http`（HTTP 不支持 UDP） |
| `UPSTREAM_HOST` | `auto` | 镜像模式用 `127.0.0.1`，NAT 模式用 Windows 网关 |
| `UPSTREAM_PORT` | `7897` | |
| `UPSTREAM_UDP` | `true` | 上游节点是否转发 UDP |
| `PUBLIC_DNS` | `1.1.1.1`、`8.8.8.8`（TCP） | 经上游查询 |
| `LAN_DNS` | `auto` | 内网域名用 WSL 原本的解析器；`none` 关闭 |
| `LAN_DOMAINS` | `+.lan +.local +.internal` | |
| `EXCLUDE_CIDRS` | 空 | 额外不进 TUN 的网段（私有网段已默认排除） |
| `BLOCK_IPV6` | `true` | TUN 只处理 IPv4，拦掉公网 IPv6 防止绕过 |
| `LOG_LEVEL` | `warning` | 设为 `info` 可看到每条被接管的连接 |
| `VERIFY_URLS` | 两个 204 地址 | 启动后实测用 |

### 按请求控制

`/etc/wsl-netproxy/rules.list`，从上到下匹配，没匹配到的走代理：

```
DOMAIN-SUFFIX,example.com,DIRECT
DOMAIN-KEYWORD,telemetry,REJECT
IP-CIDR,203.0.113.0/24,REJECT
PROCESS-NAME,apt-get,DIRECT
```

类型：`DOMAIN`、`DOMAIN-SUFFIX`、`DOMAIN-KEYWORD`、`IP-CIDR`、`DST-PORT`、`PROCESS-NAME`。动作：`PROXY`、`DIRECT`、`REJECT`。

这些规则**只对进入 TUN 的流量生效**。读代理变量的程序由上游代理决定走向。想让某个程序也受规则控制，运行它时去掉代理变量：`env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY 命令`。

## 改动了系统的哪些地方

- 文件：`/usr/local/bin/wsl-netproxy`、`/usr/local/lib/wsl-netproxy/`、`/etc/wsl-netproxy/`、`/var/lib/wsl-netproxy/`、五个 systemd 单元。
- 运行时：TUN 网卡 `wnp0`、路由规则（含优先级 8999 的 fwmark 规则）、`/etc/resolv.conf` 指向 `198.18.0.2`、公网 IPv6 不可达路由。停止服务后全部还原。
- 安装不修改代理环境变量或 `/etc/wsl.conf`；只有显式迁移才改用户文件。不开监听端口给局域网，不启用 mihomo 控制接口。

## 限制

- **不是防泄漏开关。** 服务停止、崩溃或重启期间，流量会直接从本地网络出去。
- **上游代理退出后，被接管的外网访问会失败。** `sudo wsl-netproxy stop` 恢复直连（设了代理变量的程序仍指向上游）。
- **公网 `ping` 不通。** SOCKS/HTTP 代理不传 ICMP，请用 `curl` 判断网络。
- **内网网段不走代理**（`10/8`、`172.16/12`、`192.168/16`、`100.64/10` 等）。
- **已在运行的 Docker 容器**不会随服务启停更新 DNS，需要重启容器。
- **不要同时开 Windows 的 TUN 模式**，地址段可能冲突。
- 走 `PROXY` 的流量最终怎么出去，仍由 Windows 代理自己的规则决定。

## 排错

| 现象 | 检查 |
|---|---|
| 全部超时，但 Windows 正常 | `sudo nft list ruleset`，找 `hook output ... policy drop`。要看完整输出，这类表常排在 Docker 的表后面 |
| 停掉某个服务后别的服务也停了 | `systemctl list-dependencies --reverse 服务名` |
| 域名解析绕过了代理 | `cat /etc/resolv.conf` 应指向 `198.18.0.2`；`systemctl status wsl-netproxy-dns.path` |
| 域名解析到奇怪的 `127.x` 地址 | 多半是 Windows 上的软件在改 DNS，本项目运行时公网域名经上游解析 |

## 测试情况

```bash
tests/unit.sh                           # 不需要 root，不改网络
tests/e2e-docker.sh /path/to/mihomo     # 需要 Docker 和 /dev/net/tun
```

- 自动化测试覆盖：配置生成与输入校验、DNS 接管与还原、容器内的 TUN 路由、DNS 劫持、经上游访问、`DIRECT`（无环路）、`REJECT`、`PROCESS-NAME`、安装/应用/回滚/卸载流程。
- 安装流程测试用的是**模拟的 `systemctl`**，systemd 单元只做过 `systemd-analyze verify`。
- 同样的设计在一台镜像模式 WSL + Clash Verge 上手工部署验证过（含发行版重启后自启）；**本安装脚本尚未在真实 WSL 上完整跑过**。
- NAT 网络模式、arm64、`wsl --shutdown` 后的自启还没有验证。欢迎反馈。

## 许可

MIT。mihomo 本身是 GPL-3.0，本仓库不分发它，安装时从官方发布页下载。
