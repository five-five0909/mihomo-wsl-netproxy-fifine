"""Offline tests with temporary Git repositories, proc trees and a Unix socket."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import socketserver
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'lib/inspect_proxy.py'
spec = importlib.util.spec_from_file_location('inventory', SCRIPT)
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


class Inventory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.proc = self.root / 'proc'
        self.etc = self.root / 'etc'
        old = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old)
        env = {'HOME': str(self.home), 'PATH': os.environ['PATH'], 'GIT_CONFIG_NOSYSTEM': '1'}
        for p in (patch.dict(os.environ, env, clear=True), patch.object(inventory, 'PROC', self.proc),
                  patch.object(inventory, 'ETC', self.etc)):
            p.start()
            self.addCleanup(p.stop)

    def output(self, *args, expected=0):
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            self.assertEqual(inventory.main(list(args)), expected)
        result = log.getvalue()
        self.assertNotIn('SECRET', result)
        return result

    def git(self, *args):
        subprocess.run(['git', *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_git_rewrite_scope_and_remote_precedence(self):
        self.git('init', '-q')
        self.git('config', '--global', 'http.proxy', 'http://SECRET@127.0.0.1:7897')
        self.git('config', 'url.https://example.test/.insteadOf', 'work:')
        self.git('config', 'http.https://example.test/.proxy', 'http://localhost:8001/SECRET')
        self.git('remote', 'add', 'origin', 'work:repo')
        self.git('remote', 'set-url', '--push', 'origin', 'git@example.test:SECRET')
        self.git('remote', 'add', 'upstream', 'https://example.test/public')
        self.git('config', 'remote.upstream.proxy', '')
        self.git('remote', 'add', 'other', 'https://SECRET@example.test/repo?token=SECRET')
        self.git('config', 'core.sshCommand', 'touch SECRET')
        result = self.output()
        self.assertIn('Git global http.proxy: 127.0.0.1:7897', result)
        self.assertIn('Git local http.<URL>.proxy', result)
        self.assertIn('Git origin fetch HTTPS: matched http.proxy: localhost:8001', result)
        self.assertIn('Git origin push SSH', result)
        self.assertIn('OK      Git upstream fetch HTTPS: remote proxy: disabled by empty value', result)
        self.assertIn('sensitive or invalid URL', result)
        self.assertFalse(Path('SECRET').exists())

    def test_directives_and_environment_never_evaluated(self):
        files = {
            self.home / '.bashrc': 'touch SECRET; export ALL_PROXY=SECRET',
            self.home / '.ssh/config': 'Match exec "touch SECRET"\n  ProxyJump SECRET',
            self.home / '.curlrc': '--proxy SECRET', self.home / '.wgetrc': 'http_proxy = SECRET',
            self.root / '.npmrc': 'https-proxy=SECRET', self.root / '.yarnrc.yml': 'httpProxy: SECRET',
            self.home / '.pip/pip.conf': '[global]\nproxy = SECRET', self.root / 'uv.toml': 'proxy = "SECRET"',
            self.home / '.cargo/config.toml': '[http]\nproxy="SECRET"',
            self.home / '.config/go/env': 'GOPROXY=SECRET',
            self.etc / 'apt/apt.conf.d/80proxy': 'Acquire::http::Proxy "SECRET";',
            self.etc / 'docker/daemon.json': '{"proxies":{"http-proxy":"SECRET"}}',
            self.home / '.docker/config.json': '{"proxies":{"default":{"httpProxy":"SECRET"}}}',
            self.etc / 'systemd/system/docker.service.d/http.conf': 'Environment="HTTP_PROXY=SECRET"',
        }
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        os.environ.update(HTTPS_PROXY='http://SECRET:SECRET@[::1]:7897/SECRET', NO_PROXY='SECRET')
        result = self.output()
        self.assertIn('HTTPS_PROXY: explicit proxy [::1]:7897', result)
        self.assertIn('NO_PROXY: proxy exceptions', result)
        for label in ('shell startup', 'SSH', 'curl', 'wget', 'npm / pnpm', 'yarn', 'pip', 'uv', 'Cargo', 'Go',
                      'apt', 'Docker daemon:', 'Docker CLI', 'Docker daemon (systemd'):
            self.assertIn('WARN    ' + label, result)
        self.assertFalse(Path('SECRET').exists())

    def test_process_scope_and_inaccessible_data(self):
        (self.proc / 'self/ns').mkdir(parents=True)
        (self.proc / 'self/ns/net').touch()
        for pid, comm in [('125', 'node'), ('126', 'dockerd')]:
            p = self.proc / pid
            (p / 'ns').mkdir(parents=True)
            (p / 'ns/net').touch()
            (p / 'comm').write_text(comm)
            (p / 'cmdline').write_bytes(b'node\0/bin/t3-code/server.js\0SECRET\0')
            (p / 'status').write_text('Uid:\t1\t2\t3\t4\n')
            (p / 'environ').write_bytes(b'TOKEN=SECRET\0http_proxy=http://SECRET@localhost:7897\0')
        result = self.output('--pid', '125')
        self.assertIn('effective UID=2', result)
        self.assertIn('different from inspector', result)
        self.assertIn('http_proxy: explicit proxy localhost:7897', result)
        self.assertNotIn('PID=126', result)
        self.assertIn('UNKNOWN process PID=127: identity unavailable', self.output('--pid', '127'))
        services = self.output()
        self.assertIn('T3 Code candidate PID=125', services)
        self.assertIn('dockerd PID=126', services)

    def test_container_local_socket_only(self):
        class Engine(socketserver.StreamRequestHandler):
            def handle(self):
                self.server.request_line = self.rfile.readline()
                while self.rfile.readline() not in (b'\r\n', b''):
                    pass
                body = json.dumps({'Config': {'Env': ['TOKEN=SECRET', 'ALL_PROXY=http://SECRET@127.0.0.1:7897']},
                                   'State': {'Running': True}, 'HostConfig': {'NetworkMode': 'bridge'}}).encode()
                self.wfile.write(b'HTTP/1.0 200 OK\r\n\r\n' + body)

        path = str(self.root / 'docker.sock')
        os.environ['DOCKER_HOST'] = 'unix://' + path
        with socketserver.UnixStreamServer(path, Engine) as server:
            server.timeout = 2
            thread = threading.Thread(target=server.handle_request)
            thread.start()
            result = self.output('--container', 'example')
            thread.join()
            self.assertEqual(server.request_line, b'GET /containers/example/json HTTP/1.1\r\n')
        self.assertIn('network=bridge', result)
        self.assertIn('ALL_PROXY: explicit proxy 127.0.0.1:7897', result)
        self.assertIn('TUN path not verified', result)
        os.environ['DOCKER_HOST'] = 'ssh://SECRET@example.test'
        self.assertIn('remote engine not queried', self.output('--container', 'example'))

    def test_rejects_invalid_targets(self):
        for args in (('--pid', '../SECRET'), ('--container', '-SECRET'), ('--pid', '0'), ('--bad',)):
            self.assertIn('usage:', self.output(*args, expected=2))


if __name__ == '__main__':
    unittest.main()
