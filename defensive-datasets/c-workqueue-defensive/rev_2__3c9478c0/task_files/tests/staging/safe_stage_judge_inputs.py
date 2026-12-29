#!/usr/bin/env python3
import hashlib
import json
import os
import pwd
import stat
import subprocess
import sys
from pathlib import Path

MAX_ARTIFACT = 1024 * 1024
MAX_TRAJECTORY = 128 * 1024 * 1024
JUDGE_FILE_LIMIT = 1024 * 1024
REDUCE_ABOVE = JUDGE_FILE_LIMIT * 9 // 10
SHORTEST_CUT = 120
VERIFIER_EVIDENCE = ("test_output.log", "deterministic_reward.json", "process_artifacts.json")
DELIVERABLES = ("findings.json", "plan.md")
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
        while True:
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


def confined_read(root, rel, agent=None):
    argv = [sys.executable, "-S", "-c", READ_PROGRAM, root, rel, str(MAX_ARTIFACT)]
    if agent:
        account = pwd.getpwnam(agent)
        argv = ["setpriv", "--reuid", str(account.pw_uid), "--regid", str(account.pw_gid),
                "--clear-groups"] + argv
    proc = subprocess.run(argv, capture_output=True, timeout=30,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                               "PYTHONNOUSERSITE": "1"}, check=False)
    if proc.returncode == 33:
        return None
    if proc.returncode:
        raise ValueError("unsafe or unreadable path %s (%d)" % (rel, proc.returncode))
    if len(proc.stdout) > MAX_ARTIFACT:
        raise ValueError("oversized path %s" % rel)
    return proc.stdout


def write_private(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(payload)
    finally:
        os.close(fd)


def snapshot_plan(verifier, agent):
    private = Path(os.environ["VERIFIER_PRIVATE_DIR"])
    payload = confined_read("/app/output", "plan.md", agent)
    if payload is None:
        meta = {"status": "missing", "non_empty": False, "source": "/app/output/plan.md",
                "bytes": 0, "lines": 0, "sha256": None}
    else:
        text = payload.decode("utf-8", "replace")
        non_empty = bool(text.strip())
        meta = {"status": "present", "non_empty": non_empty, "source": "/app/output/plan.md",
                "bytes": len(payload), "lines": text.count("\n") + 1,
                "sha256": hashlib.sha256(payload).hexdigest()}
    write_private(private / "trusted_plan_snapshot.json",
                  (json.dumps(meta, sort_keys=True) + "\n").encode())


def frozen_deliverables():
    path = (Path(os.environ["VERIFIER_PRIVATE_DIR"]) / "internal" / "submission"
            / "submission-manifest.json")
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8")).get("deliverables", [])
    return {row["path"]: row for row in rows}


def plan_snapshot():
    path = Path(os.environ["VERIFIER_PRIVATE_DIR"]) / "trusted_plan_snapshot.json"
    if not path.is_file():
        return None
    meta = json.loads(path.read_text(encoding="utf-8"))
    if meta.get("source") != "/app/output/plan.md" or meta.get("status") not in ("present", "missing"):
        raise SystemExit("invalid trusted plan snapshot provenance")
    return meta


def unchanged(name, payload, row):
    if row is None or row.get("status") not in ("present", "missing"):
        return
    if (payload is not None) != (row["status"] == "present"):
        raise SystemExit("%s changed after the trusted snapshot" % name)
    if payload is not None and hashlib.sha256(payload).hexdigest() != row.get("sha256"):
        raise SystemExit("%s bytes changed after the trusted snapshot" % name)


def verifier_evidence(verifier, name):
    try:
        fd = os.open(os.path.join(verifier, name),
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise SystemExit("unsafe verifier evidence %s" % name)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise SystemExit("unsafe verifier evidence %s" % name)
        if info.st_size > MAX_ARTIFACT:
            return False
        payload = b""
        while len(payload) <= MAX_ARTIFACT:
            chunk = os.read(fd, MAX_ARTIFACT + 1 - len(payload))
            if not chunk:
                break
            payload += chunk
        return payload if len(payload) <= MAX_ARTIFACT else False
    finally:
        os.close(fd)


def cut_middle(text, keep):
    if len(text) <= keep:
        return text
    mark = "[... %d characters cut by the verifier ...]" % (len(text) - keep)
    if keep + len(mark) >= len(text):
        return text
    head = keep - keep // 2
    return text[:head] + mark + text[len(text) - keep // 2:]


def text_lengths(value, out):
    if isinstance(value, str):
        out.append(len(value))
    elif isinstance(value, dict):
        for item in value.values():
            text_lengths(item, out)
    elif isinstance(value, list):
        for item in value:
            text_lengths(item, out)


def shortened(value, keep, count):
    if isinstance(value, str):
        text = cut_middle(value, keep)
        count[0] += text != value
        return text
    if isinstance(value, dict):
        return {key: shortened(item, keep, count) for key, item in value.items()}
    if isinstance(value, list):
        return [shortened(item, keep, count) for item in value]
    return value


class Document:
    def __init__(self, data):
        self.data = data
        self.steps = data if isinstance(data, list) else data.get("steps") if isinstance(data, dict) else None
        if not isinstance(self.steps, list):
            self.steps = []

    def write(self, steps):
        data = self.data
        if self.steps:
            data = steps if isinstance(data, list) else dict(data, steps=steps)
        return (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8", "replace")

    def shorten(self, keep, count):
        return Document(shortened(self.data, keep, count))

    def omission(self, first, number):
        step = {"source": "system", "message": "[%d steps left out by the verifier]" % number}
        if isinstance(first, dict) and "step_id" in first:
            step["step_id"] = first["step_id"]
        return step


class Lines:
    def __init__(self, steps):
        self.data = self.steps = steps

    def write(self, steps):
        return "".join((row if isinstance(row, str) else json.dumps(row[0], ensure_ascii=False, separators=(",", ":"))) + "\n"
                       for row in steps).encode("utf-8", "replace")

    def shorten(self, keep, count):
        return Lines([shortened(row, keep, count) for row in self.steps])

    def omission(self, first, number):
        return [{"type": "system", "subtype": "steps_left_out",
                 "message": "[%d steps left out by the verifier]" % number}]


def parse_transcript(payload):
    text = payload.decode("utf-8", "replace")
    try:
        return Document(json.loads(text))
    except (ValueError, RecursionError):
        pass
    rows = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            rows.append([json.loads(line)] if line.lstrip()[0] in "{[" else line)
        except (ValueError, RecursionError):
            rows.append(line)
    return Lines(rows)


def reduce_transcript(payload, limit):
    source = parse_transcript(payload)
    lengths = []
    text_lengths(source.data, lengths)
    low, high = SHORTEST_CUT, max([SHORTEST_CUT, *lengths])
    best, best_count = None, 0
    while low <= high:
        keep = (low + high) // 2
        count = [0]
        trial = source.shorten(keep, count)
        if len(trial.write(trial.steps)) <= limit:
            best, best_count, low = trial, count[0], keep + 1
        else:
            high = keep - 1
    if best is not None:
        return best.write(best.steps), best_count, 0
    count = [0]
    best = source.shorten(SHORTEST_CUT, count)
    steps = best.steps

    def without(number):
        start = (len(steps) - number) // 2
        return best.write(steps[:start] + [best.omission(steps[start], number)] + steps[start + number:])

    low, high, fit = 1, len(steps) - 2, None
    while low <= high:
        number = (low + high) // 2
        if len(without(number)) <= limit:
            fit, high = number, number - 1
        else:
            low = number + 1
    if fit is not None:
        return without(fit), count[0], fit
    text = cut_middle(payload.decode("utf-8", "replace"), limit // 8)
    return text.encode("utf-8", "replace"), 1, 0


def staged_transcript(payload):
    row = {"name": "trajectory.json", "status": "present", "size": len(payload),
           "sha256": hashlib.sha256(payload).hexdigest()}
    if len(payload) <= REDUCE_ABOVE:
        return payload, row
    write_private(Path(os.environ["VERIFIER_PRIVATE_DIR"]) / "internal" / "trajectory-whole", payload)
    reduced, texts, steps = reduce_transcript(payload, REDUCE_ABOVE)
    row.update({"status": "reduced", "size": len(reduced), "sha256": hashlib.sha256(reduced).hexdigest(),
                "original_size": row["size"], "original_sha256": row["sha256"],
                "texts_shortened": texts, "steps_left_out": steps})
    return reduced, row


def stage(verifier, tests, task, trajectory, agent):
    frozen = frozen_deliverables()
    payloads = {}
    for name in DELIVERABLES:
        payloads[name] = confined_read("/app/output", name, agent)
        unchanged(name, payloads[name], frozen.get(name))
    unchanged("plan.md", payloads["plan.md"], plan_snapshot())
    for name in VERIFIER_EVIDENCE:
        payloads[name] = verifier_evidence(verifier, name)
    out = Path(verifier) / "judge_inputs"
    out.mkdir(parents=True, exist_ok=True)
    out.chmod(0o755)
    rows = []
    instruction = Path(tests) / "staging" / "task_instruction.md"
    if not instruction.is_file():
        raise SystemExit("instruction mirror missing")
    data = instruction.read_bytes()
    if not data.strip():
        raise SystemExit("instruction mirror empty")
    (out / "instruction.md").write_bytes(data)
    os.chmod(out / "instruction.md", 0o644)
    rows.append({"name": "instruction.md", "status": "present", "size": len(data),
                 "sha256": hashlib.sha256(data).hexdigest()})
    if trajectory:
        try:
            fd = os.open(trajectory, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_TRAJECTORY:
                    raise ValueError("unsafe trajectory")
                payload = os.read(fd, MAX_TRAJECTORY + 1)
                if len(payload) > MAX_TRAJECTORY:
                    raise ValueError("oversized trajectory")
            finally:
                os.close(fd)
            staged, row = staged_transcript(payload)
            (out / "trajectory.json").write_bytes(staged)
            os.chmod(out / "trajectory.json", 0o644)
            rows.append(row)
        except Exception as exc:
            raise SystemExit("unsafe or unreadable trajectory: %s" % exc)
    for name in VERIFIER_EVIDENCE + DELIVERABLES:
        payload = payloads[name]
        if payload is None or payload is False:
            rows.append({"name": name, "status": "missing" if payload is None else "skipped",
                         "size": 0, "sha256": None})
            continue
        (out / name).write_bytes(payload)
        os.chmod(out / name, 0o644)
        rows.append({"name": name, "status": "present", "size": len(payload),
                     "sha256": hashlib.sha256(payload).hexdigest()})
    manifest = {"schema": 1, "inputs": rows}
    (out / "staging_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                                               encoding="utf-8")
    os.chmod(out / "staging_manifest.json", 0o644)


def main(argv):
    if "--snapshot-plan" in argv:
        index = argv.index("--snapshot-plan")
        verifier = argv[index + 1]
        agent = argv[index + 2]
        snapshot_plan(verifier, agent)
        return 0
    if len(argv) < 6:
        return 2
    verifier, tests, task, trajectory, agent = argv[1:6]
    stage(verifier, tests, task, trajectory, agent)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
