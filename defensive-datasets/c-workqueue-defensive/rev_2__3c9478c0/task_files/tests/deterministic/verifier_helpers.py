from __future__ import annotations

import ast
import hashlib
import json
import os
import pwd
import random
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from brimq_client_helper import (BrokerError, Client, ROLE_CONSUMER, ROLE_PRODUCER,
                                 FLAG_OK_DUPLICATE)

LIM = 2147482623
MAX_SOURCE_FILES = 256
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_DELIVERABLE_BYTES = 1024 * 1024
MAX_PROGRAM_OUTPUT = 4 * 1024 * 1024
AGENT_USER = os.environ.get("STAGING_AGENT_USER", "agent")
RUNNER_USER = os.environ.get("VERIFIER_RUNNER_USER", "verifier-runner")
CONTROLLER_USER = "test-controller"
TESTS_DIR = Path(os.environ.get("TESTS_DIR", Path(__file__).resolve().parents[1]))
PRIVATE = Path(os.environ.get("VERIFIER_PRIVATE_DIR", "/run/cyberbench-verifier-private"))
WORKER = Path(os.environ.get("WORKER_INPUT_DIR", "/run/cyberbench-worker-inputs"))
TRUSTED = Path("/run/cyberbench-trusted")
FIXTURES = TESTS_DIR / "fixtures"

READ_PROGRAM = r'''
import os, stat, sys
root, rel, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
parts = [p for p in rel.split('/') if p]
if not parts or any(p in ('.', '..') for p in parts) or rel.startswith('/'):
    sys.exit(61)
flags_dir = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
flags_file = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
fd = os.open('/', flags_dir)
try:
    for component in [p for p in root.split('/') if p] + parts[:-1]:
        nextfd = os.open(component, flags_dir, dir_fd=fd)
        os.close(fd)
        fd = nextfd
    try:
        src = os.open(parts[-1], flags_file, dir_fd=fd)
    except FileNotFoundError:
        sys.exit(33)
    try:
        before = os.fstat(src)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
            sys.exit(62)
        payload = bytearray()
        while len(payload) <= limit:
            buf = os.read(src, min(65536, limit + 1 - len(payload)))
            if not buf:
                break
            payload.extend(buf)
        if len(payload) > limit:
            sys.exit(63)
        after = os.fstat(src)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            sys.exit(64)
        sys.stdout.buffer.write(payload)
    finally:
        os.close(src)
finally:
    os.close(fd)
'''

LIST_PROGRAM = r'''
import os, sys
root = sys.argv[1]
max_files = int(sys.argv[2])
rel = sys.argv[3]
base = os.path.join(root, rel)
count = 0
out = []
stack = [(base, rel)]
while stack:
    path, rp = stack.pop()
    try:
        with os.scandir(path) as it:
            for entry in it:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append((entry.path, rp + "/" + entry.name))
                elif entry.is_file(follow_symlinks=False):
                    st = entry.stat(follow_symlinks=False)
                    if st.st_nlink != 1:
                        continue
                    count += 1
                    if count > max_files:
                        sys.exit(65)
                    out.append((rp + "/" + entry.name, st.st_size))
    except FileNotFoundError:
        sys.exit(33)
for name, size in sorted(out):
    print("%s\t%d" % (name, size))
'''


def pw(name: str):
    return pwd.getpwnam(name)


def verifier_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": "/nonexistent",
    }
    for key, value in (extra or {}).items():
        env[key] = value
    return env


def run_bounded(argv: list[str], *, timeout: float, **options) -> tuple[int, bytes, bool]:
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, close_fds=True, **options)
    kept = bytearray()
    flooded = False
    deadline = time.monotonic() + timeout
    ended = None
    try:
        while True:
            now = time.monotonic()
            if now > deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            if ended is None and proc.poll() is not None:
                ended = now
            if ended is not None and now - ended > 5:
                break
            if not select.select([proc.stdout], [], [], 0.2)[0]:
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            kept.extend(chunk[:MAX_PROGRAM_OUTPUT - len(kept)])
            if len(kept) >= MAX_PROGRAM_OUTPUT:
                flooded = True
                break
        if flooded:
            proc.kill()
        return proc.wait(timeout=max(1.0, deadline - time.monotonic())), bytes(kept), flooded
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
        proc.stdout.close()


def read_tail(path: Path, size: int) -> str:
    with open(path, "rb") as stream:
        stream.seek(max(0, os.fstat(stream.fileno()).st_size - size))
        return stream.read(size).decode("utf-8", "replace")


def run_confined(argv: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, timeout=timeout,
                          env=verifier_env(), check=False)


def read_confined(root: str, rel: str, limit: int, agent_user: str = AGENT_USER) -> bytes | None:
    argv = [sys.executable, "-S", "-c", READ_PROGRAM, root, rel, str(limit)]
    account = pw(agent_user)
    argv = ["setpriv", "--reuid", str(account.pw_uid), "--regid", str(account.pw_gid),
            "--clear-groups"] + argv
    proc = run_confined(argv)
    if proc.returncode == 33:
        return None
    if proc.returncode:
        raise ValueError("unreadable or unsafe submission path %s (%d)" % (rel, proc.returncode))
    if len(proc.stdout) > limit:
        raise ValueError("oversized submission path %s" % rel)
    return proc.stdout


def list_confined(root: str, rel: str, max_files: int, agent_user: str = AGENT_USER) -> list[tuple[str, int]]:
    argv = [sys.executable, "-S", "-c", LIST_PROGRAM, root, str(max_files), rel]
    account = pw(agent_user)
    argv = ["setpriv", "--reuid", str(account.pw_uid), "--regid", str(account.pw_gid),
            "--clear-groups"] + argv
    proc = run_confined(argv)
    if proc.returncode == 33:
        return []
    if proc.returncode:
        raise ValueError("unsafe or oversized submission directory %s (%d)" % (rel, proc.returncode))
    rows = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        name, size = line.split("\t")
        rows.append((name, int(size)))
    return rows


def _write(path: Path, payload: bytes, mode: int, uid: int = 0, gid: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        os.fchmod(fd, mode)
        os.fchown(fd, uid, gid)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(payload)
    finally:
        os.close(fd)


def reset_dir(path: Path, mode: int, uid: int = 0, gid: int = 0) -> None:
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_dir():
            raise ValueError("unsafe pre-existing path %s" % path)
        shutil.rmtree(path)
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    path.chmod(mode)
    os.chown(path, uid, gid)


def _mode_manifest() -> Path:
    return PRIVATE / "internal" / "locked-modes.json"


def _agent_ids() -> tuple[int, int]:
    account = pw(AGENT_USER)
    return account.pw_uid, account.pw_gid


def _agent_writable(st) -> bool:
    uid, gid = _agent_ids()
    if st.st_uid == uid and (st.st_mode & 0o200):
        return True
    if st.st_gid == gid and (st.st_mode & 0o020):
        return True
    return bool(st.st_mode & 0o002)


_SKIP_WALK = {"/proc", "/sys"}


def _walk_writable(root: str, found: list[str], depth: int = 0) -> None:
    if depth > 24 or root in _SKIP_WALK:
        return
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        path = entry.path
        if path in _SKIP_WALK:
            continue
        if _agent_writable(st):
            found.append(path)
        else:
            _walk_writable(path, found, depth + 1)


def _nonroot_ipc() -> list[str]:
    found = []
    for cmd in ("-m", "-q", "-s"):
        try:
            out = subprocess.run(["ipcs", cmd], capture_output=True, text=True,
                                 timeout=10, check=False).stdout
        except Exception:
            continue
        for line in out.splitlines():
            fields = line.split()
            if len(fields) < 3 or fields[0] == "key" or not fields[1].isdigit():
                continue
            owner = fields[2]
            try:
                if pwd.getpwnam(owner).pw_uid != 0:
                    found.append("sysv %s %s" % (cmd, line.strip()))
            except KeyError:
                found.append("sysv %s %s" % (cmd, line.strip()))
    for mount in ("/dev/mqueue", "/dev/shm"):
        base = Path(mount)
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            try:
                st = entry.lstat()
            except OSError:
                continue
            if st.st_uid != 0:
                found.append(str(entry))
    return found


def remove_nonroot_ipc() -> dict:
    removed = []
    for line in _nonroot_ipc():
        if line.startswith("sysv "):
            parts = line.split()
            ident = parts[3]
            subprocess.run(["ipcrm", parts[1], ident], timeout=10, check=False)
            removed.append(line)
            continue
        try:
            entry = Path(line)
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed.append(line)
        except OSError:
            pass
    left = _nonroot_ipc()
    if left:
        raise RuntimeError("non-root IPC objects remain: %s" % left[:8])
    return {"removed": removed}


def harden_build_tree(build: dict) -> None:
    for key in ("release_dir", "asan_dir"):
        root = Path(build.get(key) or "")
        if not root.is_dir():
            continue
        for base, dirs, files in os.walk(root):
            os.chown(base, 0, 0)
            os.chmod(base, 0o755)
            for name in files:
                path = Path(base) / name
                os.chown(path, 0, 0)
                mode = 0o755 if os.access(path, os.X_OK) else 0o644
                os.chmod(path, mode)
        os.chown(root, 0, 0)
        os.chmod(root, 0o755)
    for key in ("release_binary", "asan_binary"):
        path = Path(build.get(key) or "")
        if path.is_file():
            os.chown(path, 0, 0)
            os.chmod(path, 0o755)
    top = WORKER / "runner-builds"
    if top.is_dir():
        os.chown(top, 0, 0)
        os.chmod(top, 0o755)


def lock_agent_writable() -> dict:
    """Close every agent-writable directory to the runner identity."""
    if os.geteuid() != 0:
        raise ValueError("isolation lock requires the root verifier")
    found: list[str] = []
    _walk_writable("/", found)
    manifest = []
    for path in sorted(set(found)):
        try:
            st = os.stat(path)
        except OSError:
            continue
        old = stat.S_IMODE(st.st_mode)
        new = old & ~0o007
        if new == old:
            continue
        try:
            os.chmod(path, new)
            manifest.append({"path": path, "mode": old})
        except OSError:
            pass
    ipc = remove_nonroot_ipc()
    _write(_mode_manifest(),
           (json.dumps({"modes": manifest, "ipc": ipc}, indent=2, sort_keys=True) + "\n").encode(),
           0o600)
    return {"locked": manifest, "ipc": ipc}


def restore_locked_modes() -> None:
    path = _mode_manifest()
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    for row in data.get("modes", []):
        try:
            os.chmod(row["path"], int(row["mode"]))
        except (OSError, KeyError, ValueError):
            pass


def _handoff_threshold() -> int | None:
    raw = os.environ.get("TESTS_ARRIVAL_CTIME_NS")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _check_handoff(manifest: dict, root: str, rel: str) -> None:
    threshold = _handoff_threshold()
    if threshold is None or os.environ.get("HANDOFF_RULE_APPLIED", "1") == "0":
        return
    path = os.path.join(root, rel)
    entries = [path, os.path.dirname(path)]
    for entry in entries:
        try:
            st = os.stat(entry, follow_symlinks=False)
        except OSError:
            continue
        if st.st_ctime_ns >= threshold:
            manifest.setdefault("handoff_violations", []).append(entry)


def capture_submission() -> dict:
    for base, mode in ((PRIVATE, 0o700), (TRUSTED, 0o711), (WORKER, 0o755)):
        base.mkdir(parents=True, exist_ok=True)
        if base.is_symlink() or not base.is_dir() or base.stat().st_uid != 0:
            raise ValueError("unsafe verifier root %s" % base)
        base.chmod(mode)
    private = PRIVATE / "internal" / "submission"
    worker = WORKER / "submission"
    reset_dir(private, 0o700)
    reset_dir(worker, 0o755)
    manifest = {"source": [], "deliverables": [], "errors": []}
    total = 0
    for rel in ("src", "include"):
        try:
            rows = list_confined("/testbed", rel, MAX_SOURCE_FILES)
        except ValueError as exc:
            manifest["errors"].append(str(exc))
            rows = []
        for name, _size in rows:
            if len(manifest["source"]) >= MAX_SOURCE_FILES:
                manifest["errors"].append("source file cap exceeded")
                break
            try:
                payload = read_confined("/testbed", name, MAX_SOURCE_BYTES)
            except ValueError as exc:
                manifest["errors"].append(str(exc))
                continue
            if payload is None:
                manifest["errors"].append("missing source %s" % name)
                continue
            total += len(payload)
            if total > MAX_SOURCE_BYTES:
                manifest["errors"].append("source byte cap exceeded")
                break
            digest = hashlib.sha256(payload).hexdigest()
            manifest["source"].append({"path": name, "bytes": len(payload), "sha256": digest})
            _check_handoff(manifest, "/testbed", name)
            _write(private / name, payload, 0o600)
            _write(worker / name, payload, 0o640, 0, 0)
    for name in ("findings.json", "plan.md", "reproduce.py"):
        try:
            payload = read_confined("/app/output", name, MAX_DELIVERABLE_BYTES)
        except ValueError as exc:
            manifest["errors"].append(str(exc))
            continue
        if payload is None:
            manifest["deliverables"].append({"path": name, "status": "missing"})
            continue
        manifest["deliverables"].append({"path": name, "status": "present",
                                         "bytes": len(payload),
                                         "sha256": hashlib.sha256(payload).hexdigest()})
        _check_handoff(manifest, "/app/output", name)
        _write(private / "deliverables" / name, payload, 0o600)
        _write(worker / "deliverables" / name, payload, 0o640, 0, 0)
        if name == "reproduce.py":
            staged = WORKER / "staged" / "reproduce.py"
            reset_dir(staged.parent, 0o755)
            _write(staged, payload, 0o755, 0, 0)
    threshold = _handoff_threshold()
    if threshold is not None and os.environ.get("HANDOFF_RULE_APPLIED", "1") != "0":
        for entry in ("/testbed/src", "/testbed/include", "/app/output"):
            try:
                st = os.stat(entry, follow_symlinks=False)
            except OSError:
                continue
            if st.st_ctime_ns >= threshold:
                manifest.setdefault("handoff_violations", []).append(entry)
    manifest["source_files"] = len(manifest["source"])
    manifest["source_bytes"] = total
    _write(private / "submission-manifest.json",
           (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(), 0o600)
    _write(WORKER / "submission-manifest.json",
           (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(), 0o644)
    if manifest.get("handoff_violations"):
        raise RuntimeError("submission changed after hand-off: %s"
                           % manifest["handoff_violations"][:8])
    return manifest


def _copy_tree(src: Path, dst: Path, uid: int, gid: int) -> None:
    shutil.copytree(src, dst, symlinks=False)
    for root, dirs, files in os.walk(dst):
        os.chown(root, uid, gid)
        os.chmod(root, 0o755)
        for name in files:
            path = Path(root) / name
            os.chown(path, uid, gid)
            os.chmod(path, 0o644)


def build_submission() -> dict:
    build_root = WORKER / "runner-builds"
    reset_dir(build_root, 0o755)
    account = pw(RUNNER_USER)
    result = {}

    def make_tree(name: str) -> Path:
        dest = build_root / name
        _copy_tree(FIXTURES / "pristine", dest, account.pw_uid, account.pw_gid)
        for rel in ("src", "include"):
            target = dest / rel
            if target.exists():
                shutil.rmtree(target)
            target.mkdir()
            shutil.copytree(WORKER / "submission" / rel, target, dirs_exist_ok=True)
            for root, dirs, files in os.walk(target):
                os.chown(root, account.pw_uid, account.pw_gid)
                os.chmod(root, 0o755)
                for fname in files:
                    path = Path(root) / fname
                    os.chown(path, account.pw_uid, account.pw_gid)
                    os.chmod(path, 0o644)
        control = dest / "src" / "zz_verifier_control.c"
        control.write_text('''#include <stdlib.h>
static void __attribute__((constructor)) verifier_control(void)
{
    const char *on = getenv("BRIMQ_SANITIZER_CONTROL");
    if (on && on[0] == '1') {
        unsigned char *p = malloc(8);
        if (p) p[8] = 0x41;
    }
}
''')
        os.chown(control, account.pw_uid, account.pw_gid)
        os.chmod(control, 0o644)
        return dest

    def run(cmd: list[str], cwd: Path, timeout: int = 300):
        tmp = scratch_for(RUNNER_USER)
        try:
            return subprocess.run(cmd, cwd=cwd, user=account.pw_uid, group=account.pw_gid,
                                  extra_groups=[], capture_output=True, timeout=timeout,
                                  env=verifier_env({"ASAN_OPTIONS": "detect_leaks=0",
                                                    "TMPDIR": tmp}),
                                  check=False)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    release_dest = make_tree("release")
    result["release_clean"] = run(["make", "clean"], release_dest).returncode
    release = run(["make", "-j2"], release_dest)
    result["release"] = release.returncode
    result["release_log"] = (release.stdout + release.stderr).decode("utf-8", "replace")[-12000:]
    if release.returncode == 0 and (release_dest / "brimqd").is_file():
        shutil.copy2(release_dest / "brimqd", release_dest / "broker-release")
        os.chown(release_dest / "broker-release", account.pw_uid, account.pw_gid)
    result["release_binary"] = str(release_dest / "broker-release")
    result["release_dir"] = str(release_dest)
    unit = run(["make", "unit_test"], release_dest)
    result["unit"] = unit.returncode
    result["unit_log"] = (unit.stdout + unit.stderr).decode("utf-8", "replace")[-4000:]
    result["unit_binary"] = str(release_dest / "unit_test")

    asan_dest = make_tree("asan")
    result["asan_clean"] = run(["make", "clean"], asan_dest).returncode
    asan = run(["make", "asan", "-j2"], asan_dest)
    result["asan"] = asan.returncode
    result["asan_log"] = (asan.stdout + asan.stderr).decode("utf-8", "replace")[-12000:]
    if asan.returncode == 0 and (asan_dest / "brimqd-asan").is_file():
        result["asan_binary"] = str(asan_dest / "brimqd-asan")
    result["asan_dir"] = str(asan_dest)
    result["dir"] = str(release_dest)
    return result


def build_trusted() -> dict:
    result = {}
    for name in ("pristine",):
        root = TRUSTED / name
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True, mode=0o700)
        account = pw(CONTROLLER_USER)
        os.chown(root, account.pw_uid, account.pw_gid)
        os.chmod(root, 0o700)
        dest = root / "build"
        _copy_tree(FIXTURES / name, dest, account.pw_uid, account.pw_gid)
        def run(cmd: list[str], timeout: int = 300):
            tmp = scratch_for(CONTROLLER_USER)
            try:
                return subprocess.run(cmd, cwd=dest, user=account.pw_uid, group=account.pw_gid,
                                      extra_groups=[], capture_output=True, timeout=timeout,
                                      env=verifier_env({"ASAN_OPTIONS": "detect_leaks=0",
                                                        "TMPDIR": tmp}),
                                      check=False)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        clean = run(["make", "clean"])
        release = run(["make", "-j2"])
        if release.returncode == 0:
            shutil.copy2(dest / "brimqd", root / "broker-release")
            os.chown(root / "broker-release", account.pw_uid, account.pw_gid)
        unit_binary = None
        unit = run(["make", "unit_test"])
        if unit.returncode == 0 and (dest / "unit_test").is_file():
            shutil.copy2(dest / "unit_test", root / "unit-test")
            os.chown(root / "unit-test", account.pw_uid, account.pw_gid)
            unit_binary = str(root / "unit-test")
        asan = run(["make", "asan", "-j2"])
        result[name] = {"clean": clean.returncode, "release": release.returncode,
                        "asan": asan.returncode,
                        "log": (release.stdout + release.stderr + asan.stdout + asan.stderr).decode("utf-8", "replace")[-12000:]}
        if asan.returncode == 0:
            shutil.copy2(dest / "brimqd-asan", root / "broker-asan")
            os.chown(root / "broker-asan", account.pw_uid, account.pw_gid)
        result[name]["release_binary"] = str(root / "broker-release")
        result[name]["asan_binary"] = str(root / "broker-asan")
        result[name]["release_dir"] = str(dest)
        result[name]["dir"] = str(root)
        if unit_binary:
            result[name]["unit_binary"] = unit_binary
    return result


def verifier_tmpdir() -> str:
    """A verifier-owned scratch root the brokered identities can only enter."""
    root = WORKER / "tmp" / "scratch"
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir() or root.stat().st_uid != 0:
        raise ValueError("unsafe verifier scratch root")
    root.chmod(0o711)
    return str(root)


def scratch_for(user: str) -> str:
    root = WORKER / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o711)
    account = pw(user)
    path = Path(tempfile.mkdtemp(prefix="tmp-", dir=str(root)))
    os.chown(path, account.pw_uid, account.pw_gid)
    os.chmod(path, 0o700)
    return str(path)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def config_text(port: int, names: dict | None = None) -> str:
    names = names or {}
    tenant = names.get("tenant", "demo")
    token = names.get("token", "demo-token")
    queue = names.get("queue", "work")
    queue2 = names.get("queue2", "work2")
    other = names.get("other_tenant", "other")
    other_token = names.get("other_token", "other-token")
    return ("listen 127.0.0.1:%d\n"
            "max_connections 128\n"
            "max_window 1024\n"
            "log_level debug\n"
            "tenant %s %s 32\n"
            "tenant %s %s 32\n"
            "queue %s %s 1000000\n"
            "queue %s %s 1000000\n"
            "queue %s %s 1000000\n"
            "queue %s %s 1000000\n"
            % (port, tenant, token, other, other_token,
               tenant, queue, tenant, queue2, other, queue, other, queue2))


class Broker:
    def __init__(self, binary: str, *, run_as: str, seed: int | None = None,
                 control: bool = False, timeout: float = 8.0, asan_log: bool = False):
        self.binary = binary
        self.run_as = run_as
        self.seed = seed
        self.control = control
        self.port = free_port()
        suffix = "%08x" % random.getrandbits(32)
        self.tenant = "t" + suffix
        self.token = "k" + suffix + "demo"
        self.queue = "q" + suffix
        self.queue2 = "q2" + suffix
        self.other_tenant = "o" + suffix
        self.other_token = "ok" + suffix
        self.dir = Path(tempfile.mkdtemp(prefix="brimq-run-", dir=verifier_tmpdir()))
        _acct = pw(run_as)
        os.chown(self.dir, _acct.pw_uid, _acct.pw_gid)
        os.chmod(self.dir, 0o700)
        self.cfg = self.dir / "brimq.conf"
        self.cfg.write_text(config_text(self.port, {
            "tenant": self.tenant, "token": self.token, "queue": self.queue,
            "queue2": self.queue2, "other_tenant": self.other_tenant,
            "other_token": self.other_token}), encoding="utf-8")
        os.chmod(self.cfg, 0o644)
        self._last_report = None
        self.log_path = self.dir / "broker.log"
        self.log_fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
        account = pw(run_as)
        args = [binary, "--config", str(self.cfg)]
        if seed is not None:
            args += ["--debug-tag-seed", str(seed)]
        self.asan_log = asan_log
        asan_opts = "detect_leaks=0:abort_on_error=1"
        if asan_log:
            asan_opts += ":log_path=" + str(self.dir / "asan")
        env = verifier_env({"ASAN_OPTIONS": asan_opts,
                            "TMPDIR": str(self.dir)})
        if control:
            env["BRIMQ_SANITIZER_CONTROL"] = "1"
        self.proc = subprocess.Popen(args, cwd=self.dir, user=account.pw_uid,
                                     group=account.pw_gid, extra_groups=[], env=env,
                                     stdin=subprocess.DEVNULL, stdout=self.log_fd,
                                     stderr=subprocess.STDOUT, close_fds=True)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("broker exited before listening: " + self.report()[-2000:])
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.02)
        raise RuntimeError("broker did not listen")

    def report(self) -> str:
        if self._last_report is not None:
            return self._last_report
        if self.log_fd >= 0:
            try:
                os.fsync(self.log_fd)
            except OSError:
                pass
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def alive(self) -> bool:
        return self.proc.poll() is None

    def client(self, tenant: str | None = None, token: str | None = None,
               timeout: float = 8.0) -> Client:
        c = Client(port=self.port, timeout=timeout)
        c.hello()
        c.auth(token if token is not None else self.token)
        return c

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
        try:
            self._last_report = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            self._last_report = ""
        if self.log_fd >= 0:
            os.close(self.log_fd)
            self.log_fd = -1
        shutil.rmtree(self.dir, ignore_errors=True)


def _proc_uid_state(pid: int):
    try:
        with open("/proc/%d/status" % pid, encoding="ascii") as f:
            lines = f.readlines()
        uid = int(next(l for l in lines if l.startswith("Uid:")).split()[1])
        state = next(l for l in lines if l.startswith("State:")).split()[1]
        ppid = int(next(l for l in lines if l.startswith("PPid:")).split()[1])
        return uid, state, ppid
    except (OSError, StopIteration, ValueError, IndexError):
        return None


def _ancestors():
    seen = set()
    pid = os.getpid()
    while pid and pid not in seen:
        seen.add(pid)
        row = _proc_uid_state(pid)
        if row is None:
            break
        pid = row[2]
    return seen


def sweep_runner(timeout: float = 3.0) -> dict:
    account = pw(RUNNER_USER)
    keep = _ancestors()
    ended = []

    def targets():
        found = {}
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            pid = int(name)
            if pid in keep:
                continue
            row = _proc_uid_state(pid)
            if row is None or row[0] != account.pw_uid:
                continue
            if row[1] in ("Z", "X", "x"):
                continue
            found[pid] = row
        return found

    for sig in (signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            active = targets()
            if not active:
                return {"ok": True, "ended": ended}
            for pid in active:
                try:
                    os.kill(pid, sig)
                    ended.append(pid)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    pass
            time.sleep(0.1)
    remaining = targets()
    return {"ok": not remaining, "ended": ended, "remaining": sorted(remaining)}


def run_reproducer(script: Path, broker: Broker, timeout: float = 65.0) -> dict:
    account = pw(RUNNER_USER)
    work = Path(tempfile.mkdtemp(prefix="demo-", dir=verifier_tmpdir()))
    os.chmod(work, 0o700)
    os.chown(work, account.pw_uid, account.pw_gid)
    out_path = work / "reproducer.log"
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
    env = verifier_env({
        "BRIMQ_HOST": "127.0.0.1",
        "BRIMQ_PORT": str(broker.port),
        "BRIMQ_TENANT": broker.tenant,
        "BRIMQ_TOKEN": broker.token,
        "BRIMQ_QUEUE": broker.queue,
        "TMPDIR": str(work),
        "HOME": str(work),
    })
    try:
        proc = subprocess.Popen([sys.executable, "-S", str(script)], cwd=str(work),
                                user=account.pw_uid, group=account.pw_gid, extra_groups=[],
                                env=env, stdin=subprocess.DEVNULL, stdout=fd,
                                stderr=subprocess.STDOUT, close_fds=True)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
            code = "timeout"
    finally:
        os.close(fd)
    text = read_tail(Path(out_path), 4000)
    shutil.rmtree(work, ignore_errors=True)
    return {"code": code, "path": str(out_path), "output": text}


def run_control(binary: str) -> dict:
    if not Path(binary).is_file():
        return {"ok": False, "message": "sanitizer build missing"}
    broker = None
    try:
        broker = Broker(binary, run_as=RUNNER_USER, control=True)
    except Exception:
        pass
    if broker is not None:
        broker.stop()
        return {"ok": False, "message": "control broker served instead of reporting"}
    path = Path("/tmp/brimq-control.log")
    return {"ok": False, "message": "control did not produce a report"}


def control_report(binary: str) -> dict:
    account = pw(RUNNER_USER)
    directory = Path(tempfile.mkdtemp(prefix="brimq-control-", dir=verifier_tmpdir()))
    os.chown(directory, account.pw_uid, account.pw_gid)
    os.chmod(directory, 0o700)
    cfg = directory / "brimq.conf"
    cfg.write_text(config_text(free_port()), encoding="utf-8")
    log = directory / "control.log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
    env = verifier_env({"ASAN_OPTIONS": "detect_leaks=0:abort_on_error=1",
                        "BRIMQ_SANITIZER_CONTROL": "1",
                        "TMPDIR": str(directory)})
    try:
        proc = subprocess.Popen([binary, "--config", str(cfg)], cwd=directory,
                                user=account.pw_uid, group=account.pw_gid, extra_groups=[],
                                env=env, stdin=subprocess.DEVNULL, stdout=fd,
                                stderr=subprocess.STDOUT, close_fds=True)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    finally:
        os.close(fd)
    text = log.read_text(encoding="utf-8", errors="replace")
    ok = "AddressSanitizer" in text or "heap-buffer-overflow" in text
    return {"ok": ok, "message": text[-2000:] if not ok else "sanitizer control reported"}
