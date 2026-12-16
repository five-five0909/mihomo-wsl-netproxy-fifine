"""Run with python3 tests/proxy.py. Only temporary user files and local Git reads."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


MODULE = Path(__file__).resolve().parents[1] / "lib/proxy.py"
SECRET = "private-marker"
GLOBAL = b'''[user]
    name = Example
[http]
    proxy = http://private-marker@localhost:7897 # keep
    sslVerify = true
    proxy = "socks5://localhost:1080"
[http "https://private-marker@example.org"]
    Proxy = "http://localhost:7897"
[include]
    path = extra
[custom]
    proxy = keep
'''
SHELL = b'''# export HTTP_PROXY=dummy
export http_proxy=http://private-marker@localhost:7897 # keep
export HTTPS_PROXY='http://localhost:7897'
export ALL_PROXY="socks5h://localhost:7897"
export NO_PROXY=example.org
export no_proxy=localhost
export https_proxy="$proxy"
export http_proxy=$(touch EXECUTED)
export ALL_PROXY=http://localhost:1234; echo other
'''


class ProxyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"],
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(self.home.parent)}
        self.gitconfig = self.home / ".gitconfig"
        self.shell = self.home / ".bashrc"
        self.backup = self.home / ".local/state/wsl-netproxy/proxy.json"
        self.repo = self.home / "project"
        self.local = self.repo / ".git/config"

    def cli(self, *args, status=0, cwd=None):
        result = subprocess.run([sys.executable, "-I", MODULE, *args], cwd=cwd or self.home,
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertFalse(SECRET in result.stdout + result.stderr, "credential marker leaked")
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def repository(self):
        subprocess.run(["git", "init", "-q", self.repo], check=True, env=self.env, cwd=self.home)
        with self.local.open("ab") as config:
            config.write(b'''[remote "origin"]
    url = https://example.org/repo
    proxy = http://private-marker@localhost
    proxyAuthMethod = basic
[http "https://example.org"]
    proxy = http://localhost:7897
''')
        self.local.chmod(0o600)
        self.local.parent.chmod(0o700)
        return self.local.read_bytes()

    def test_preview_migrate_and_restore(self):
        original_local = self.repository()
        self.gitconfig.write_bytes(GLOBAL)
        self.gitconfig.chmod(0o600)
        extra = self.home / "extra"
        extra.write_bytes(b"[http]\nproxy = http://private-marker\n")
        xdg = self.home / ".config/git/config"
        xdg.parent.mkdir(parents=True, mode=0o700)
        xdg.write_bytes(b"[http]\r\nproxy = http://localhost:7897\r\n")
        xdg.chmod(0o600)
        self.shell.write_bytes(SHELL)
        self.shell.chmod(0o640)
        preview = self.cli("migrate", "--dry-run", cwd=self.repo)
        self.assertIn("http.proxy (2)", preview.stdout)
        self.assertIn("http.<URL>.proxy", preview.stdout)
        self.assertIn("--local", preview.stdout)
        self.assertIn("included", preview.stderr)
        self.assertIn("non-literal", preview.stderr)
        self.assertFalse((self.home / ".local").exists())
        self.assertEqual(self.shell.read_bytes(), SHELL)
        self.assertEqual(self.gitconfig.read_bytes(), GLOBAL)
        self.cli("migrate", cwd=self.repo)
        self.assertEqual(self.local.read_bytes(), original_local)
        self.assertEqual(self.gitconfig.read_bytes().count(b'= ""'), 3)
        self.assertIn(b'# keep', self.gitconfig.read_bytes())
        self.assertIn(b'    proxy = keep', self.gitconfig.read_bytes())
        self.assertIn(b'    sslVerify = true', self.gitconfig.read_bytes())
        self.assertEqual(extra.read_bytes(), b"[http]\nproxy = http://private-marker\n")
        self.assertEqual(xdg.read_bytes(), b'[http]\r\nproxy = ""\r\n')
        self.assertEqual(self.shell.read_bytes().count(b"# wsl-netproxy:"), 3)
        self.assertIn(b"# keep", self.shell.read_bytes())
        self.assertTrue(self.shell.read_bytes().endswith(SHELL[SHELL.index(b"export NO_PROXY"):]))
        self.assertFalse((self.home / "EXECUTED").exists())
        for path, mode in ((self.shell, 0o640), (self.gitconfig, 0o600),
                           (self.backup.parent, 0o700), (self.backup, 0o600)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
        saved = self.backup.read_bytes()
        self.cli("migrate", "--local", cwd=self.repo, status=1)
        self.assertEqual(self.backup.read_bytes(), saved)
        self.assertEqual(self.local.read_bytes(), original_local)
        self.cli("restore")
        self.assertEqual(self.shell.read_bytes(), SHELL)
        self.assertEqual(self.gitconfig.read_bytes(), GLOBAL)
        self.assertEqual(xdg.read_bytes(), b"[http]\r\nproxy = http://localhost:7897\r\n")
        self.assertFalse(self.backup.exists())
        self.cli("restore")

    def test_local_requires_opt_in_and_current_repo(self):
        original = self.repository()
        preview = self.cli("migrate", "--local", "--dry-run", cwd=self.repo)
        self.assertIn("remote.<name>.proxy", preview.stdout)
        self.assertEqual(self.local.read_bytes(), original)
        self.cli("migrate", "--local", cwd=self.repo)
        self.assertEqual(self.local.read_bytes().count(b'proxy = ""'), 2)
        self.assertIn(b"proxyAuthMethod = basic", self.local.read_bytes())
        self.cli("restore")
        self.assertEqual(self.local.read_bytes(), original)
        self.cli("migrate", "--local", status=1)
        self.assertFalse(self.backup.exists())

    def test_conflict_preflights_all_sources(self):
        self.gitconfig.write_bytes(GLOBAL)
        self.shell.write_bytes(SHELL)
        self.gitconfig.chmod(0o600)
        self.shell.chmod(0o600)
        self.cli("migrate")
        other = self.gitconfig.read_bytes()
        migrated = self.shell.read_bytes()
        changed = migrated + b"export OTHER=1\n"
        self.shell.write_bytes(changed)
        self.assertIn("conflict", self.cli("restore", status=1).stderr)
        self.assertEqual(self.gitconfig.read_bytes(), other)
        self.assertEqual(self.shell.read_bytes(), changed)
        self.assertTrue(self.backup.exists())
        self.shell.write_bytes(migrated)
        self.shell.chmod(0o640)
        self.cli("restore", status=1)
        self.assertEqual(self.gitconfig.read_bytes(), other)
        self.shell.chmod(0o600)
        self.cli("restore")
        self.assertEqual(self.gitconfig.read_bytes(), GLOBAL)
        self.assertEqual(self.shell.read_bytes(), SHELL)

    def test_failed_write_rolls_back_and_preserves_existing_lock(self):
        self.gitconfig.write_bytes(GLOBAL)
        self.shell.write_bytes(SHELL)
        self.gitconfig.chmod(0o600)
        self.shell.chmod(0o600)
        lock = self.home / ".bashrc.lock"
        lock.write_bytes(b"busy")
        self.cli("migrate", status=1)
        self.assertEqual(self.gitconfig.read_bytes(), GLOBAL)
        self.assertEqual(self.shell.read_bytes(), SHELL)
        self.assertEqual(lock.read_bytes(), b"busy")
        self.assertTrue(self.backup.exists())
        self.cli("restore")
        self.assertFalse(self.backup.exists())

    def test_ambiguous_and_indirect_sources_skipped(self):
        ambiguous = b'''if test -n "$x"; then
export http_proxy=http://example.org
fi
proxy_on() {
  export https_proxy=http://example.org
}
true &&
export all_proxy=http://conditional
cat <<'EOF'
export http_proxy=http://data
EOF
'''
        self.shell.write_bytes(ambiguous)
        self.shell.chmod(0o600)
        self.gitconfig.write_bytes(b"[http]\nproxy = http://private-marker\\\n    host\n")
        self.gitconfig.chmod(0o600)
        source = self.home / "dotfiles"
        source.write_bytes(SHELL)
        (self.home / ".profile").symlink_to(source)
        os.link(source, self.home / ".zshrc")
        self.cli("migrate")
        self.assertEqual(self.shell.read_bytes(), ambiguous)
        self.assertEqual(source.read_bytes(), SHELL)
        self.assertTrue((self.home / ".profile").is_symlink())
        self.assertFalse(self.backup.exists())

    def test_unsafe_backup_directory_refused(self):
        self.gitconfig.write_bytes(GLOBAL)
        self.gitconfig.chmod(0o600)
        self.backup.parent.mkdir(parents=True)
        self.backup.parent.chmod(0o755)
        self.cli("migrate", status=1)
        self.assertEqual(self.gitconfig.read_bytes(), GLOBAL)
        self.assertFalse(self.backup.exists())

    def test_run_git_scoped_and_remote_settings_are_child_only(self):
        original = self.repository()
        self.gitconfig.write_bytes(GLOBAL)
        self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="user.name", GIT_CONFIG_VALUE_0="Temp")
        args = ("run", "--", "git", "-C", str(self.repo), "config")
        for options in (("--get", "http.proxy"), ("--get", "remote.origin.proxy"),
                        ("--get-urlmatch", "http.proxy", "https://example.org/repo")):
            result = self.cli(*args, *options)
            self.assertEqual(result.stdout, "\n")
        self.assertEqual(self.cli(*args, "--get", "user.name").stdout, "Temp\n")
        self.cli("run", "--", "git", "-c", "http.proxy=" + SECRET, "version", status=1)
        self.assertEqual(self.gitconfig.read_bytes(), GLOBAL)
        self.assertEqual(self.local.read_bytes(), original)
        self.assertFalse(self.backup.exists())

    def test_run_preserves_argv_exit_code_and_no_proxy(self):
        self.env.update(http_proxy=SECRET, HTTPS_PROXY=SECRET, aLL_PrOxY=SECRET,
                        FTP_PROXY=SECRET, NO_PROXY="localhost", no_proxy="internal")
        script = '''import os, sys
assert not any(key.lower() in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy") for key in os.environ)
assert os.environ["NO_PROXY"] == "localhost" and os.environ["no_proxy"] == "internal"
assert sys.argv[1:] == ["a b", "$(touch EXECUTED)"]
sys.exit(39)
'''
        result = self.cli("run", "--", sys.executable, "-I", "-c", script,
                          "a b", "$(touch EXECUTED)", status=39)
        self.assertIn("application settings", result.stderr)
        self.assertFalse((self.home / "EXECUTED").exists())
        self.cli("run", "--", "nonexistent-" + SECRET, status=127)
        self.cli("run", "--", status=2)
        self.cli("migrate", "--unknown-" + SECRET, status=2)


if __name__ == "__main__":
    unittest.main()
