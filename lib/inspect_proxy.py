"""Read-only, offline inventory of potential application-level TUN bypasses."""

from contextlib import closing
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
from urllib.parse import urlsplit


PROC = Path('/proc')
ETC = Path('/etc')
LIMIT = 2 * 1024 * 1024
PROXY_KEYS = {
    'http_proxy', 'https_proxy', 'all_proxy', 'ftp_proxy', 'no_proxy',
    'npm_config_proxy', 'npm_config_http_proxy', 'npm_config_https_proxy',
    'npm_config_noproxy', 'yarn_http_proxy', 'yarn_https_proxy', 'pip_proxy',
    'cargo_http_proxy', 'git_proxy_command', 'git_ssh_command', 'git_ssh',
    'goproxy', 'gonoproxy', 'uv_http_proxy', 'uv_https_proxy',
}


def report(status, subject, detail):
    print(f'{status:7} {subject}: {detail}')


def endpoint(value):
    # Never print an arbitrary authority, userinfo, path, query, or command.
    try:
        parsed = urlsplit(value if '://' in value else '//' + value)
        host = parsed.hostname
        if not host or '%' in host:
            return 'set (redacted)'
        if host != 'localhost':
            address = ipaddress.ip_address(host)
            host = str(address) if address.version == 4 else f'[{address}]'
        return host if parsed.port is None else f'{host}:{parsed.port}'
    except ValueError:
        return 'set (redacted)'


def environment(subject, entries):
    found = False
    for entry in entries:
        key, sep, value = entry.partition('=')
        if not sep or not value or not key.isascii() or key.lower() not in PROXY_KEYS:
            continue
        found = True
        lower = key.lower()
        if lower in ('goproxy', 'gonoproxy'):
            detail = 'Go module source policy, not a transport proxy'
        elif lower.endswith(('no_proxy', 'noproxy')):
            detail = 'proxy exceptions set; application-dependent'
        elif lower.startswith('git_'):
            detail = 'Git transport override; command not evaluated'
        else:
            detail = 'explicit proxy ' + endpoint(value)
        report('WARN', subject, f'{key}: {detail}')
    if not found:
        report('OK', subject, 'no recognized nonempty proxy variables in snapshot')


def read_text(path):
    # A project-local config may be a FIFO or an unexpectedly large file.
    with open(path, 'rb', opener=lambda p, f: os.open(p, f | os.O_NONBLOCK)) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError
        data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise OSError
        return data.decode(errors='replace')


def scan(subject, pattern, paths, directories=()):
    """Look for directives, not effective settings. Never source or expand them."""
    regex = re.compile(pattern, re.I | re.ASCII)
    unreadable = False
    for directory, suffix in directories:
        try:
            paths.extend(path for path in directory.iterdir() if path.name.endswith(suffix))
        except FileNotFoundError:
            pass
        except OSError:
            unreadable = True
    checked = hits = 0
    for path in dict.fromkeys(paths):
        try:
            text = read_text(path)
        except FileNotFoundError:
            continue
        except OSError:
            unreadable = True
            continue
        checked += 1
        for line in text.splitlines():
            line = line.lstrip()
            if not line.startswith(('#', ';', '//')) and regex.search(line):
                hits += 1
                break
    if hits:
        report('WARN', subject, f'possible override in {hits} file(s); check scope and precedence')
    elif checked:
        report('OK', subject, f'no matching directives in {checked} file(s) read')
    if unreadable or not checked:
        report('UNKNOWN', subject, 'some files unreadable' if unreadable else 'no readable candidate files')


def config_files(home, cwd):
    def location(key, default):
        return Path(os.environ.get(key) or default)

    xdg = location('XDG_CONFIG_HOME', home / '.config')
    parents = [cwd, *cwd.parents]
    startup = r'\b(?:' + '|'.join(PROXY_KEYS) + r')\b|\bwsl-netproxy\s+env\b'
    scan('shell startup / environment', startup,
         [home / name for name in ('.profile', '.bashrc', '.bash_profile', '.bash_login', '.zshrc', '.zprofile', '.zshenv')]
         + [xdg / 'fish/config.fish', ETC / 'profile', ETC / 'bash.bashrc', ETC / 'environment'],
         [(ETC / 'profile.d', '.sh'), (xdg / 'environment.d', '.conf'), (ETC / 'environment.d', '.conf')])
    scan('systemd manager / service environment', startup,
         [ETC / 'systemd/system.conf', ETC / 'systemd/user.conf'],
         [(ETC / 'systemd/system.conf.d', '.conf'), (ETC / 'systemd/user.conf.d', '.conf'),
          (ETC / 'systemd/system', '.service'), (xdg / 'systemd/user', '.service')])
    scan('curl (.curlrc)', r'^(?:--)?(?:proxy|preproxy|noproxy|socks\w*|config)\b|^-[xK]',
         [location('CURL_HOME', home) / '.curlrc', xdg / 'curlrc', home / '.curlrc', ETC / 'curlrc'])
    scan('wget (.wgetrc)', r'^(?:(?:use|http|https|ftp|no)_?)?proxy\s*=',
         [ETC / 'wgetrc', location('WGETRC', home / '.wgetrc')])
    proxy = r'^[\s"\']*(?:(?:http|https|no)[_-]?)?proxy\b'
    scan('npm / pnpm (.npmrc)', proxy,
         [ETC / 'npmrc', home / '.npmrc', xdg / 'pnpm/rc',
          location('NPM_CONFIG_USERCONFIG', location('npm_config_userconfig', home / '.npmrc')),
          location('NPM_CONFIG_GLOBALCONFIG', ETC / 'npmrc')]
         + [p / '.npmrc' for p in parents] + [p / 'pnpm-workspace.yaml' for p in parents])
    scan('yarn (.yarnrc / .yarnrc.yml)', proxy,
         [p / name for p in [home, *parents] for name in ('.yarnrc', '.yarnrc.yml')])
    pip = [ETC / 'pip.conf', ETC / 'xdg/pip/pip.conf', home / '.pip/pip.conf', xdg / 'pip/pip.conf',
           location('PIP_CONFIG_FILE', xdg / 'pip/pip.conf')]
    if os.environ.get('VIRTUAL_ENV'):
        pip.append(Path(os.environ['VIRTUAL_ENV']) / 'pip.conf')
    scan('pip (pip.conf)', proxy, pip)
    scan('uv (uv.toml / pyproject.toml; check HTTP(S)_PROXY)', proxy,
         [ETC / 'uv/uv.toml', xdg / 'uv/uv.toml'] + [p / name for p in parents for name in ('uv.toml', 'pyproject.toml')])
    cargo = [location('CARGO_HOME', home / '.cargo')] + [p / '.cargo' for p in parents]
    scan('Cargo (config / config.toml)', r'^(?:http\.)?proxy\s*=',
         [p / name for p in cargo for name in ('config', 'config.toml')])
    scan('Go (module policy, not transport proxy)', r'^GO(?:NO)?PROXY=',
         [] if os.environ.get('GOENV') == 'off' else [location('GOENV', xdg / 'go/env')])
    scan('apt (apt.conf / apt.conf.d)', r'\bproxy\b|\bproxy-auto-detect\b',
         [ETC / 'apt/apt.conf', location('APT_CONFIG', ETC / 'apt/apt.conf')], [(ETC / 'apt/apt.conf.d', '')])
    scan('SSH (ProxyCommand / ProxyJump)', r'^Proxy(?:Command|Jump)\b',
         [home / '.ssh/config', ETC / 'ssh/ssh_config'],
         [(home / '.ssh/config.d', ''), (ETC / 'ssh/ssh_config.d', '.conf')])
    report('UNKNOWN', 'SSH effective route', 'Host/Match, other Includes and commands not evaluated')
    scan('Docker daemon (systemd / defaults)', startup + r'|--(?:http|https|no)-proxy\b',
         [ETC / 'default/docker', ETC / 'systemd/system/docker.service', xdg / 'systemd/user/docker.service'],
         [(ETC / 'systemd/system/docker.service.d', '.conf'), (xdg / 'systemd/user/docker.service.d', '.conf')])
    docker_config('Docker CLI (new containers / builds)', docker_path(home))
    docker_config('Docker daemon', ETC / 'docker/daemon.json')
    docker_config('Docker daemon (rootless)', xdg / 'docker/daemon.json')


def git(*args):
    # Built-ins only: no fetch, credential helper, remote helper, or SSH -G (Match exec).
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_TRACE')}
    try:
        result = subprocess.run(['git', '--no-pager', *args], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return os.fsdecode(result.stdout)
    if result.returncode == 1 and args[0] == 'config':
        return ''  # no matching key
    return None


def git_inventory():
    pattern = r'^(http(\..*)?\.proxy|remote\..*\.proxy|core\.(sshcommand|gitproxy))$'
    raw = git('config', '--null', '--show-scope', '--get-regexp', pattern)
    if raw is None:
        report('UNKNOWN', 'Git config', 'Git missing, unsupported or config unreadable')
        return
    records = raw.rstrip('\0').split('\0')
    overrides = {}
    for scope, entry in zip(records[::2], records[1::2]):
        key, _, value = entry.partition('\n')
        if scope not in ('global', 'local', 'system', 'worktree', 'command'):
            scope = 'unknown scope'
        if key.startswith('remote.'):
            label = 'remote.<name>.proxy'
            overrides[key[7:-6]] = value
        elif key.startswith('http.'):
            label = 'http.proxy' if key == 'http.proxy' else 'http.<URL>.proxy'
        else:
            report('WARN', f'Git {scope}', 'core.sshCommand / core.gitProxy configured; not executed')
            continue
        report('WARN' if value else 'OK', f'Git {scope} {label}',
               endpoint(value) if value else 'disabled by empty value at this scope')
    if not raw:
        report('OK', 'Git config', 'no matching proxy or SSH overrides')
    names = git('remote')
    if not names:
        report('UNKNOWN', 'Git remotes', 'no remotes or repository unavailable in current directory')
        return
    for number, remote in enumerate(names.splitlines(), 1):
        label = 'Git ' + (remote if remote in ('origin', 'upstream') else f'remote #{number}')
        fetch = git('remote', 'get-url', '--all', '--', remote)
        push = git('remote', 'get-url', '--push', '--all', '--', remote)
        for mode, urls in [('fetch', fetch), ('push', push)]:
            if not urls:
                report('UNKNOWN', f'{label} {mode}', 'URL unavailable')
            elif mode == 'fetch' or urls != fetch:
                for url in urls.splitlines():
                    git_url(f'{label} {mode}', url, overrides.get(remote))


def git_url(label, url, override):
    if re.match(r'(?i)^https?://', url):
        label += ' ' + url.partition(':')[0].upper()
        if override is not None:
            value = override
            source = 'remote proxy'
        else:
            # Do not place credentials or query tokens from a remote into argv.
            try:
                parsed = urlsplit(url)
                if not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
                    raise ValueError
            except ValueError:
                report('UNKNOWN', label, 'sensitive or invalid URL; skipped http.proxy matching')
                return
            match = git('config', '--null', '--get-urlmatch', 'http.proxy', url)
            if match is None:
                report('UNKNOWN', label, 'http.proxy matching failed')
                return
            if not match:
                report('OK', label, 'no matching Git http.proxy; check environment separately')
                return
            value = match.rstrip('\0\n')
            source = 'matched http.proxy'
        report('WARN' if value else 'OK', label,
               f'{source}: ' + (endpoint(value) if value else 'disabled by empty value'))
    elif re.match(r'(?i)^(?:(?:git\+ssh|ssh\+git|ssh)://|[^/:\s]+:(?![:/]))', url):
        report('UNKNOWN', label + ' SSH', 'Git http.proxy does not apply; check SSH overrides')
    else:
        report('UNKNOWN', label, 'other transport; not evaluated')


def process(pid, label):
    base = PROC / str(pid)
    subject = f'{label} PID={pid}'
    try:
        uid = re.search(r'^Uid:\s+\d+\s+(\d+)', read_text(base / 'status'), re.M)
        if not uid:
            raise OSError
        euid = int(uid[1])
        report('OK' if euid == os.geteuid() else 'WARN', subject, f'effective UID={euid} (inspector UID={os.geteuid()})')
    except OSError:
        report('UNKNOWN', subject, 'identity unavailable')
    try:
        namespace = (base / 'ns/net').stat().st_ino
        same = namespace == (PROC / 'self/ns/net').stat().st_ino
        report('OK' if same else 'WARN', subject, f'netns={namespace} ({"same as" if same else "different from"} inspector)')
    except OSError:
        report('UNKNOWN', subject, 'network namespace unavailable')
    try:
        text = read_text(base / 'environ')
        if not text:
            raise OSError
        environment(subject + ' initial environment', text.split('\0'))
    except OSError:
        report('UNKNOWN', subject, 'initial environment empty or inaccessible')
    report('UNKNOWN', subject, 'live overrides and child environments not verified; check launcher before restarting')


def visible_services():
    found = set()
    try:
        processes = list(PROC.iterdir())
    except OSError:
        processes = []
    for path in processes:
        if not path.name.isdecimal():
            continue
        try:
            comm = read_text(path / 'comm').strip().lower()
            if comm == 'dockerd':
                label = 'dockerd'
            else:
                if comm in ('node', 'bun', 'electron'):
                    args = read_text(path / 'cmdline').lower().split('\0')[:3]
                    if not any(re.search(r'(?:^|/)(?:t3-?code(?:-server)?|@t3tools/server)(?:/|$)', arg) for arg in args):
                        continue
                elif comm not in ('t3', 't3code', 't3-code', 't3 code', 't3code-server', 't3-code-server'):
                    continue
                label = 'T3 Code candidate'
        except OSError:
            continue
        found.add(label)
        process(path.name, label)
    for label in ('T3 Code candidate', 'dockerd'):
        if label not in found:
            report('UNKNOWN', label, 'no recognizable visible process; use --pid PID if known')


def docker_path(home):
    return Path(os.environ.get('DOCKER_CONFIG') or home / '.docker') / 'config.json'


def docker_json(path):
    try:
        config = json.loads(read_text(path))
    except FileNotFoundError:
        return {}
    if not isinstance(config, dict):
        raise ValueError
    return config


def docker_config(label, path):
    try:
        config = docker_json(path)
    except (OSError, ValueError, RecursionError):
        report('UNKNOWN', label, 'invalid or unreadable JSON')
        return
    if config.get('proxies'):
        report('WARN', label, 'proxies section configured; check applicable daemon / context')
    else:
        report('OK', label, 'no proxies section found at standard config location')


class LocalDocker(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.host)


def container(name):
    # Only query a local Unix socket. Never let a Docker context invoke ssh or TCP.
    try:
        context = os.environ.get('DOCKER_CONTEXT')
        host = os.environ.get('DOCKER_HOST')
        if not context and not host:
            context = docker_json(docker_path(Path.home())).get('currentContext')
        if context == 'default':
            host = None
        elif context or (host and not host.startswith('unix:///')):
            report('UNKNOWN', 'Docker container', 'non-default context or remote engine not queried')
            return
        path = host[7:] if host else '/var/run/docker.sock'
        with closing(LocalDocker(path, port=80, timeout=3)) as client:
            client.request('GET', f'/containers/{name}/json', headers={'Host': 'localhost'})
            response = client.getresponse()
            if response.status != 200:
                raise ValueError
            body = response.read(LIMIT + 1)
            if len(body) > LIMIT:
                raise ValueError
            data = json.loads(body)
        mode = data['HostConfig']['NetworkMode']
        running = data['State']['Running']
        entries = data['Config']['Env'] or []
        if not isinstance(entries, list) or not all(isinstance(item, str) for item in entries):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, RecursionError, http.client.HTTPException):
        report('UNKNOWN', 'Docker container', 'local Docker inspect unavailable; check socket permissions, name and engine')
        return
    mode = mode if mode in ('host', 'bridge', 'none', 'default') else 'custom/shared'
    state = 'running' if running else 'stopped'
    report('UNKNOWN', 'Docker container', f'{state}, network={mode}; actual netns, DNS and TUN path not verified')
    environment('Docker container Config.Env', entries)
    if mode != 'host':
        report('WARN', 'Docker container', '127.0.0.1 refers to its network namespace, not necessarily the WSL host')


def main(args):
    if args and not (len(args) == 2 and (
            (args[0] == '--pid' and re.fullmatch(r'[1-9][0-9]{0,9}', args[1])) or
            (args[0] == '--container' and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,254}', args[1])))):
        print('usage: wsl-netproxy proxy inspect [--pid PID | --container NAME]', file=sys.stderr)
        return 2
    print('Offline proxy inventory: explicit proxies may bypass TUN rules. OK applies only to the named check, not traffic coverage.')
    if not args:
        report('OK', 'inspector', f'effective UID={os.geteuid()} (run as the affected user in the target repository)')
        environment('current environment', (f'{k}={v}' for k, v in os.environ.items()))
        git_inventory()
        print('Static configuration hints only: no scripts, includes or command substitutions evaluated by the file scanner.')
        config_files(Path.home(), Path.cwd())
        visible_services()
        report('UNKNOWN', 'Docker container coverage', 'inspect a specific local container with --container NAME')
        print('Review before changing: wsl-netproxy proxy migrate --dry-run; verify the actual application separately.')
    elif args[0] == '--pid':
        process(args[1], 'process')
    else:
        container(args[1])
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
