"""User-only proxy migration and one-shot execution. Never source startup files."""

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys


class Refused(Exception):
    """Only fixed, non-sensitive diagnostics belong in this exception."""


def warn(message):
    print(f"WARN: {message}", file=sys.stderr)


PROXY = rb"(?:https?|ftp|all|wss?|socks)_proxy"
EXPORT = re.compile(
    rb"([ \t]*)export[ \t]+((?i:" + PROXY + rb"))="
    rb'''(?:[a-zA-Z0-9_./:@%+\[\]-]+|'[^'\r\n]+'|"[^"$`!\\\r\n]+")'''
    rb"([ \t]+#[^\n]*|[ \t]*\r?)$"
)
SHELL_FILES = (".profile", ".bash_profile", ".bash_login", ".bashrc")
ZSH_FILES = (".zshenv", ".zprofile", ".zshrc", ".zlogin")
GIT_PROXY = re.compile(rb"(?:http(?:\..+)?|remote\..+)\.proxy")
GIT_LINE = re.compile(
    rb'([ \t]*proxy[ \t]*=[ \t]*)(?:"[^"\\\r\n]*"|[^";#\\\r\n]*?)'
    rb'([ \t]*(?:[;#].*)?\r?)$', re.I
)


def git(args, data=b"", env=None):
    # Only read via built-ins. Never send Git diagnostics, traces or values to the terminal.
    if env is None:
        env = os.environ
    env = {k: v for k, v in env.items() if not k.startswith("GIT_TRACE") and k != "GIT_CONFIG"}
    try:
        result = subprocess.run([args[0], "--no-pager", *args[1:]], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        raise Refused("Git unavailable, unsafe repository or unreadable Git configuration") from None
    return result.stdout


def run(argv):
    env = {k: v for k, v in os.environ.items() if not re.fullmatch(PROXY, os.fsencode(k), re.I)}
    if os.path.basename(argv[0]) == "git":
        # Discover scoped keys in the same repository as the command, including -C and
        # active includes. A generic http.proxy alone loses to URL-specific settings.
        index = 1
        while index < len(argv) and argv[index].startswith("-"):
            option = argv[index]
            if option == "-C" and index + 1 < len(argv):
                index += 2
            elif option.startswith(("-C", "--git-dir=", "--work-tree=")) and option != "-C":
                index += 1
            elif option in ("--no-pager", "-P", "--bare"):
                index += 1
            else:
                raise Refused("unsupported Git global option; use plain git or git -C, without -c")
        if "GIT_CONFIG_PARAMETERS" in env:
            raise Refused("inherited GIT_CONFIG_PARAMETERS may override the one-shot Git settings")
        prefix = argv[:index]
        names = git([*prefix, "config", "--includes", "--null", "--list", "--name-only"], env=env)
        keys = {b"http.proxy"}
        keys.update(name for name in names.split(b"\0") if GIT_PROXY.fullmatch(name))
        count = int(env.get("GIT_CONFIG_COUNT", "0"))
        for key in sorted(keys):
            env[f"GIT_CONFIG_KEY_{count}"] = os.fsdecode(key)
            env[f"GIT_CONFIG_VALUE_{count}"] = ""
            count += 1
        env["GIT_CONFIG_COUNT"] = str(count)
        # Refuse older Git versions which ignore GIT_CONFIG_COUNT (introduced in 2.31).
        version = git([argv[0], "version"], env=env)
        match = re.search(rb"(\d+)\.(\d+)", version)
        if not match or tuple(map(int, match.groups())) < (2, 31):
            raise Refused("run requires Git 2.31+ for process-only proxy overrides")
        warn("Git HTTP proxy overrides cover the current configuration only; SSH, other repositories "
             "and command-specific settings may still use a proxy")
    else:
        warn("only standard proxy variables cleared; application settings and child tools may still use a proxy")
    try:
        os.execvpe(argv[0], argv, env)
    except FileNotFoundError:
        warn("command not found")
        return 127
    except OSError:
        warn("cannot execute command")
        return 126


def git_entries(data):
    # Parse a snapshot, not its includes. Keep duplicate keys and order for comparison.
    out = git(["git", "config", "--no-includes", "--file", "-", "--null", "--list"], data,
              {"PATH": os.environ.get("PATH", os.defpath)})
    return [entry.partition(b"\n") for entry in out.split(b"\0") if entry]


def edit_git(data, label):
    entries = git_entries(data)
    if any(key.startswith((b"include.", b"includeif.")) for key, _, _ in entries):
        warn(f"{label}: included files not edited; their settings may still apply")
    lines = data.split(b"\n")
    matches = [(i, m) for i, line in enumerate(lines) if (m := GIT_LINE.fullmatch(line))]
    proxies = [i for i, (key, _, _) in enumerate(entries) if key.endswith(b".proxy")]
    if not any(GIT_PROXY.fullmatch(entries[i][0]) for i in proxies):
        return data
    if len(matches) != len(proxies):
        raise Refused("ambiguous or multiline Git proxy syntax; left unchanged")
    counts = {"http.proxy": 0, "http.<URL>.proxy": 0, "remote.<name>.proxy": 0}
    for index, (line, match) in zip(proxies, matches):
        key, sep, value = entries[index]
        if GIT_PROXY.fullmatch(key) and value:
            kind = "remote.<name>.proxy" if key.startswith(b"remote.") else (
                "http.proxy" if key == b"http.proxy" else "http.<URL>.proxy")
            counts[kind] += 1
            # Explicitly disable instead of exposing an inherited lower-priority proxy.
            lines[line] = match[1] + b'""' + match[2]
            entries[index] = (key, sep, b"")
    result = b"\n".join(lines)
    if result != data:
        if git_entries(result) != entries:
            raise Refused("Git configuration changed ambiguously; left unchanged")
        for kind, count in counts.items():
            if count:
                print(f"{label}: disable {kind} ({count})")
    return result


def shell_context(line, stack):
    # Recognize common compound commands, not a full shell grammar. Stop considering
    # subsequent lines once the lexical context is uncertain (e.g. a here-document).
    if b"<<" in line or line.rstrip().endswith(b"\\") or line.count(b"`") % 2:
        return False
    lexer = shlex.shlex(os.fsdecode(line), posix=True, punctuation_chars=";&|(){}")
    lexer.whitespace_split = True
    opens = {"if": "fi", "case": "esac", "for": "done", "select": "done",
             "while": "done", "until": "done", "(": ")", "{": "}"}
    start = True
    token = None
    try:
        for token in lexer:
            if token and all(c in ";&|(){}" for c in token):
                for char in token:
                    if char in opens:
                        stack.append(opens[char])
                    elif stack and char == stack[-1]:
                        stack.pop()
                start = True
            elif start and token in opens:
                stack.append(opens[token])
            elif start and stack and token == stack[-1]:
                stack.pop()
            else:
                start = token in ("then", "else", "do", "!")
    except ValueError:
        return False
    return token not in ("&&", "||", "|", "|&", "!")


def edit_shell(data, label):
    lines = data.split(b"\n")
    stack = []
    certain = True
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith(b"#"):
            continue
        match = EXPORT.fullmatch(line)
        if certain and not stack and match:
            # Leave the comment and line number, not a copy of any credentials.
            lines[i] = match[1] + b"# wsl-netproxy: disabled " + match[2] + match[3]
            print(f"{label}:{i+1}: disable literal export {match[2].decode('ascii')}")
        else:
            if re.search(rb"\b" + PROXY + rb"\b", line, re.I):
                warn(f"{label}:{i+1}: ambiguous or non-literal proxy source; left unchanged")
            certain = certain and shell_context(line, stack)
    return b"\n".join(lines)


def sources(home, local):
    override = os.environ.get("GIT_CONFIG_GLOBAL")
    if override is None:
        xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        yield home / ".gitconfig", "global ~/.gitconfig", edit_git
        if xdg.is_relative_to(home):
            yield xdg / "git/config", "global XDG git/config", edit_git
        else:
            warn("XDG_CONFIG_HOME outside HOME: skipped XDG Git config")
    elif override and Path(override).is_relative_to(home):
        yield Path(override), "global GIT_CONFIG_GLOBAL", edit_git
    else:
        warn("non-user GIT_CONFIG_GLOBAL: skipped global Git files")
    if local:
        if any(k in os.environ for k in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")):
            raise Refused("unset Git repository overrides before --local")
        path = git(["git", "rev-parse", "--git-common-dir"]).removesuffix(b"\n")
        if not path or b"\n" in path:
            raise Refused("cannot identify current repository")
        warn("--local includes the repository config shared by linked worktrees, not config.worktree")
        yield Path(os.path.abspath(os.fsdecode(path))) / "config", "local Git config", edit_git
    else:
        print("Repository Git config not selected (add --local to include it).")
    files = SHELL_FILES
    if os.environ.get("ZDOTDIR"):
        warn("custom ZDOTDIR: skipped zsh files")
    else:
        files += ZSH_FILES
    for name in files:
        yield home / name, "~/" + name, edit_shell


def snapshot(path):
    if not path.is_absolute() or path.resolve() != path:
        raise Refused("indirect or non-absolute path")
    parent = path.parent.stat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
        raise Refused("unsafe parent directory")
    if not stat.S_ISREG(path.lstat().st_mode):
        raise Refused("not a regular file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o7022 or os.listxattr(fd)):
            raise Refused("not a safe, single-link user file")
        return stream.read(), stat.S_IMODE(info.st_mode), info.st_gid


def plan(home, local):
    changes = []
    seen = set()
    for path, label, transform in sources(home, local):
        if path in seen:
            raise Refused("overlapping sources; check Git path overrides")
        seen.add(path)
        try:
            before, mode, gid = snapshot(path)
            if b"\0" in before:
                raise Refused("binary source")
            after = transform(before, label)
        except FileNotFoundError:
            continue
        except Refused as exc:
            warn(f"{label}: skipped ({exc})")
            continue
        except (OSError, RuntimeError):
            warn(f"{label}: unreadable or unsafe source; skipped")
            continue
        if before != after:
            changes.append((path, before, after, mode, gid))
    return changes


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create_private(path):
    # Explicit mode as well as umask: an inherited default ACL can bypass umask.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "wb")


def replace(path, old, new, mode, gid):
    # Respect Git's lock convention. Never truncate a pre-existing lock or source.
    lock = path.with_name(path.name + ".lock")
    with create_private(lock) as stream:
        try:
            stream.write(new)
            stream.flush()
            os.fchown(stream.fileno(), -1, gid)
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
            if snapshot(path) != (old, mode, gid):
                raise Refused("conflict: source changed during transaction")
            os.replace(lock, path)
        except BaseException:
            lock.unlink(missing_ok=True)
            raise


def apply(changes):
    completed = []
    try:
        for change in changes:
            replace(*change)
            completed.append(change)
            sync_directory(change[0].parent)
    except BaseException:
        for path, old, new, mode, gid in reversed(completed):
            try:
                replace(path, new, old, mode, gid)
                sync_directory(path.parent)
            except (Refused, OSError):
                warn("rollback conflict; check files before retrying restore")
        warn("transaction failed; backup retained for proxy restore")
        raise


def save(backup, changes):
    records = [{"path": str(path), "mode": mode, "gid": gid,
                "original": base64.b64encode(old).decode("ascii"),
                "before": digest(old), "after": digest(new)}
               for path, old, new, mode, gid in changes]
    with create_private(backup) as stream:
        try:
            stream.write(json.dumps(records).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
    sync_directory(backup.parent)


def restore(backup):
    raw, permissions, _ = snapshot(backup)
    if permissions != 0o600:
        raise Refused("unsafe backup permissions")
    changes = []
    records = json.loads(raw)
    if not isinstance(records, list) or not records:
        raise Refused("invalid backup; no changes made")
    # Preflight every file before restoring any of them. An interrupted transaction
    # can contain both original and migrated files, but never accept a third version.
    for number, record in enumerate(records, 1):
        path = Path(record["path"])
        old = base64.b64decode(record["original"], validate=True)
        if digest(old) != record["before"]:
            raise Refused("corrupt backup; no changes made")
        current, mode, gid = snapshot(path)
        if current == old:
            continue
        if digest(current) != record["after"] or mode != record["mode"] or gid != record["gid"]:
            label = path.name if path.name in SHELL_FILES + ZSH_FILES + (".gitconfig",) else "Git config"
            raise Refused(f"restore conflict in {label} (entry {number}): contents or permissions changed; "
                          "no files overwritten, backup retained")
        changes.append((path, current, old, mode, gid))
    apply(changes)
    backup.unlink()
    sync_directory(backup.parent)
    print("Proxy settings restored. Restart affected shells and background applications.")


def migrate(action, flags):
    home = Path(os.environ.get("HOME", ""))
    if not home.is_absolute() or home.stat().st_uid != os.geteuid():
        raise Refused("a user-owned absolute HOME is required")
    if os.geteuid() == 0 and os.environ.get("SUDO_USER", "root") != "root":
        raise Refused("run as the affected user without sudo")
    os.umask(0o077)
    directory = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "wsl-netproxy"
    backup = directory / "proxy.json"
    if action == "migrate":
        print("Current user only; NO_PROXY, inherited environments and other app settings are unchanged.")
        warn("traffic may go direct when TUN is down; restart affected shells and background apps after migration")
        changes = plan(home, "--local" in flags)
        if "--dry-run" in flags:
            print(f"Dry run: {len(changes)} file(s) would change. Nothing written.")
            return
        if not changes:
            print("No supported settings to migrate.")
            return
    if not directory.is_absolute() or directory.resolve() != directory:
        raise Refused("unsafe state path")
    if action == "migrate":
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    elif not directory.exists():
        print("No pending proxy backup.")
        return
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise Refused("backup directory must be owned by the current user with mode 0700")
        fcntl.flock(fd, fcntl.LOCK_EX)
        if action == "restore":
            if not os.path.lexists(backup):
                print("No pending proxy backup.")
                return
            restore(backup)
        else:
            if os.path.lexists(backup):
                raise Refused("a backup already exists; run proxy restore before migrating again")
            save(backup, changes)
            apply(changes)
            print("Migrated. Private backup: ${XDG_STATE_HOME:-$HOME/.local/state}/wsl-netproxy/proxy.json")
    finally:
        os.close(fd)


def main(args):
    if len(args) >= 3 and args[:2] == ["run", "--"]:
        return run(args[2:])
    if args == ["restore"] or (args[:1] == ["migrate"] and set(args[1:]) <= {"--dry-run", "--local"}):
        migrate(args[0], args[1:])
        return 0
    warn("usage: proxy migrate [--dry-run] [--local] | proxy restore | run -- CMD [ARG ...]")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Refused as error:
        sys.exit(f"error: {error}")
    except (OSError, RuntimeError, KeyError, TypeError, ValueError):
        sys.exit("error: cannot safely access configuration, lock or backup; check permissions and file integrity")
