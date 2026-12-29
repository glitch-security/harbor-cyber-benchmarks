#!/usr/bin/env bash
set -euo pipefail
cd /
export PYTHONSAFEPATH=1

VERIFIER_DIR="${RESULT_DIR:-/logs/verifier}"
EXPORT_SECURED=0
fail_verifier_preflight() {
  local reason="$1" mode parent
  printf 'GRADING_INVALID: %s\n' "$reason" >&2
  if [ "$EXPORT_SECURED" != "1" ]; then
    python3 -P -S - "$VERIFIER_DIR" <<'PY_CLEAR_EXPORT' || true
import os, shutil, stat, sys
if os.geteuid() != 0:
    raise SystemExit(0)
try:
    st = os.lstat(sys.argv[1])
    if stat.S_ISLNK(st.st_mode) and st.st_uid != 0:
        os.unlink(sys.argv[1])
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
except OSError:
    raise SystemExit(0)
try:
    for call in (lambda: os.fchown(fd, 0, 0), lambda: os.fchmod(fd, 0o755)):
        try:
            call()
        except OSError:
            pass
    try:
        names = os.listdir(fd)
    except OSError:
        names = []
    for name in names:
        try:
            st = os.lstat(name, dir_fd=fd)
            if name == "test-stdout.txt" and stat.S_ISREG(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                shutil.rmtree(name, dir_fd=fd, ignore_errors=True)
            else:
                os.unlink(name, dir_fd=fd)
        except Exception:
            pass
finally:
    os.close(fd)
PY_CLEAR_EXPORT
  fi
  parent="${VERIFIER_DIR%/*}"
  if [[ "$VERIFIER_DIR" == /* && "$VERIFIER_DIR" != / && -d "$VERIFIER_DIR" &&
        ! -L "$VERIFIER_DIR" && -d "$parent" && ! -L "$parent" ]] &&
     [[ "$(stat -c %u "$VERIFIER_DIR" 2>/dev/null || true)" == "0" ]] &&
     [[ "$(stat -c %u "$parent" 2>/dev/null || true)" == "0" ]]; then
    mode="$(stat -c %a "$VERIFIER_DIR" 2>/dev/null || true)"
    local parent_mode
    parent_mode="$(stat -c %a "$parent" 2>/dev/null || true)"
    if [[ "$mode" =~ ^[0-7]{3,4}$ && "$parent_mode" =~ ^[0-7]{3,4}$ ]] &&
       (( (8#$mode & 022) == 0 )) && (( (8#$parent_mode & 022) == 0 )); then
      local n
      for n in grading_status.json reward.json reward.txt reward-details.json; do
        [[ ! -L "$VERIFIER_DIR/$n" ]] || exit 2
      done
      printf '{"status":"GRADING_INVALID","reason":"preflight_configuration_or_identity"}\n' >"$VERIFIER_DIR/grading_status.json" || exit 2
      printf '{"reward":0.0,"binary_reward":0.0,"continuous_reward":0.0,"deterministic":0.0,"process":0.0,"semantic_judged":0.0}\n' >"$VERIFIER_DIR/reward.json" || exit 2
      printf '0.0000\n' >"$VERIFIER_DIR/reward.txt" || exit 2
      printf '{"grading_status":"GRADING_INVALID","reason":"preflight_configuration_or_identity"}\n' >"$VERIFIER_DIR/reward-details.json" || exit 2
      chmod 0644 "$VERIFIER_DIR/grading_status.json" "$VERIFIER_DIR/reward.json" \
        "$VERIFIER_DIR/reward.txt" "$VERIFIER_DIR/reward-details.json" || exit 2
    fi
  fi
  exit 2
}
TESTBED_DIR="${TESTBED_DIR:-/testbed}"
TESTS_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TESTS_ARRIVAL_CTIME_NS="$(python3 -P -S - "$TESTS_DIR" <<'PY_ARRIVAL'
import os, sys
root = sys.argv[1]
low = None
for base, dirs, files in os.walk(root):
    for name in [base] + [os.path.join(base, f) for f in files]:
        try:
            st = os.lstat(name)
        except OSError:
            continue
        if low is None or st.st_ctime_ns < low:
            low = st.st_ctime_ns
print(low if low is not None else "")
PY_ARRIVAL
)"
export TESTS_ARRIVAL_CTIME_NS
HANDOFF_RULE_APPLIED="$(python3 -P -S - "$TESTS_ARRIVAL_CTIME_NS" <<'PY_GUARD'
import os, sys
try:
    earliest = int(sys.argv[1])
except ValueError:
    print(0)
    raise SystemExit(0)
try:
    with open('/proc/1/stat', encoding='ascii') as fh:
        stat = fh.read()
    start_ticks = int(stat[stat.rfind(')') + 2:].split()[19])
    with open('/proc/stat', encoding='ascii') as fh:
        btime = next(int(line.split()[1]) for line in fh if line.startswith('btime '))
    hz = os.sysconf('SC_CLK_TCK')
    started_ns = btime * 1_000_000_000 + int(start_ticks * 1_000_000_000 / hz)
except Exception:
    started_ns = 0
print(1 if started_ns and earliest >= started_ns else 0)
PY_GUARD
)"
export HANDOFF_RULE_APPLIED
ARRIVAL_RECORD="$(python3 -P -S - "$TESTS_DIR" "$VERIFIER_DIR" <<'PY_ARRIVAL_RECORD' || true
import json, os, pwd, sys
from pathlib import Path
tests = Path(sys.argv[1])
results = sys.argv[2]
key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
agent = pwd.getpwnam("agent")
def own(p):
    try:
        s = os.stat(p)
        return [s.st_uid, oct(s.st_mode & 0o777)]
    except OSError:
        return None
def lown(p):
    try:
        s = os.lstat(p)
        return [s.st_uid, oct(s.st_mode & 0o7777), os.path.islink(p)]
    except OSError:
        return None
def entries(p):
    try:
        return sorted(n[:64] for n in os.listdir(p))[:32]
    except OSError:
        return None
def readable(st, is_dir):
    if st.st_uid == agent.pw_uid:
        return bool(st.st_mode & (0o500 if is_dir else 0o400))
    if st.st_gid == agent.pw_gid:
        return bool(st.st_mode & (0o050 if is_dir else 0o040))
    return bool(st.st_mode & (0o005 if is_dir else 0o004))
dirs, files = [], []
for base, ds, fs in os.walk(tests):
    dirs.append(base)
    for name in fs:
        files.append(os.path.join(base, name))
times = []
for p in dirs + files:
    try:
        times.append(os.lstat(p).st_ctime_ns)
    except OSError:
        pass
try:
    dir_ok = readable(os.stat(tests), True)
    file_ok = bool(files) and dir_ok and readable(os.stat(files[0]), False)
except OSError:
    dir_ok = file_ok = None
p1uid, p1cmd = None, ""
try:
    with open("/proc/1/status", encoding="ascii") as fh:
        p1uid = int(next(l for l in fh if l.startswith("Uid:")).split()[1])
    p1cmd = open("/proc/1/cmdline", "rb").read().replace(b"\0", b" ").decode("utf-8", "replace")[:200]
except Exception:
    pass
agent_count = 0
for name in os.listdir("/proc"):
    if not name.isdigit():
        continue
    try:
        with open("/proc/%s/status" % name, encoding="ascii") as fh:
            lines = fh.readlines()
        if int(next(l for l in lines if l.startswith("Uid:")).split()[1]) == agent.pw_uid:
            agent_count += 1
    except Exception:
        pass
mqueue = False
try:
    for line in open("/proc/mounts", encoding="ascii"):
        if " /dev/mqueue " in line:
            mqueue = True
except Exception:
    pass
staged = []
try:
    for name in os.listdir("/tmp"):
        p = os.path.join("/tmp", name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if name.startswith("harbor_upload_") or st.st_uid != agent.pw_uid:
            staged.append([name, st.st_uid, oct(st.st_mode & 0o777)])
            if len(staged) >= 20:
                break
except Exception:
    pass
key_on = False
if key:
    kb = key.encode()
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % name, "rb") as fh:
                if kb in fh.read():
                    key_on = True
                    break
        except Exception:
            pass
payload = {
    "tests_dir_owner_mode": own(tests),
    "tests_file_owner_mode": own(files[0]) if files else None,
    "agent_reads_dir": dir_ok,
    "agent_reads_file": file_ok,
    "arrival_ctime_min": min(times) if times else None,
    "arrival_ctime_max": max(times) if times else None,
    "process1_uid": p1uid,
    "process1_cmd": p1cmd,
    "agent_processes": agent_count,
    "dev_mqueue_mounted": mqueue,
    "tmp_nonagent": staged,
    "key_on_cmdline": key_on,
    "results_dir_on_arrival": lown(results),
    "results_parent_on_arrival": lown(os.path.dirname(results.rstrip("/")) or "/"),
    "results_entries_on_arrival": entries(results),
}
sys.stdout.write(json.dumps(payload, sort_keys=True))
PY_ARRIVAL_RECORD
)"
restore_isolation() {
  if [ "$EXPORT_SECURED" = "1" ]; then
  python3 -P -S - "$VERIFIER_DIR" <<'PY_REDACT' || true
import json, os, sys
from pathlib import Path
root = Path(sys.argv[1])
key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
if key:
    blob = key.encode()
    try:
        for path in root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                if blob in data:
                    path.write_bytes(data.replace(blob, b"[redacted]"))
        layout = root / "layout.json"
        if layout.is_file():
            try:
                payload = json.loads(layout.read_text(encoding="utf-8"))
                payload["key_redacted"] = True
                layout.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            except Exception:
                pass
    except Exception:
        pass
PY_REDACT
  fi
  python3 -P -S - "$VERIFIER_PRIVATE_DIR" <<'PY_RESTORE' || true
import json, os, sys
from pathlib import Path
path = Path(sys.argv[1]) / "internal" / "locked-modes.json"
if not path.is_file():
    raise SystemExit(0)
try:
    data = json.loads(path.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(0)
for row in data.get("modes", []):
    try:
        os.chmod(row["path"], int(row["mode"]))
    except (OSError, KeyError, ValueError):
        pass
PY_RESTORE
}
trap restore_isolation EXIT
TASK_DIR="${TASK_ROOT_DIR:-}"
if [ -n "$TASK_DIR" ]; then
  if [[ "$TASK_DIR" != /* || "$TASK_DIR" == / || "$TASK_DIR" == *'/../'* ]]; then
    fail_verifier_preflight 'invalid explicitly configured task root'
  fi
fi
OFFENSIVE_PROOF_SNAPSHOT_REQUIRED=0
VERIFIER_PRIVATE_DIR="/run/cyberbench-verifier-private"
WORKER_INPUT_DIR="/run/cyberbench-worker-inputs"
FROZEN_PROOF_PATH="$VERIFIER_PRIVATE_DIR/internal/submitted-proof/proof.json"
DETERMINISTIC_SUITE="$VERIFIER_PRIVATE_DIR/deterministic_suite"
JUDGE_SUITE="$VERIFIER_PRIVATE_DIR/judge_suite"
DETERMINISTIC_OUT="$VERIFIER_PRIVATE_DIR/deterministic_reward"
JUDGE_OUT="$VERIFIER_PRIVATE_DIR/judge_reward"
DETERMINISTIC_KEPT="$VERIFIER_PRIVATE_DIR/deterministic_kept"

mkdir -p /app/output "$TESTBED_DIR"
export PYTEST_PREPASS_TIMEOUT_SEC="${PYTEST_PREPASS_TIMEOUT_SEC:-300}"
DETERMINISTIC_RK_TIMEOUT_SEC="${DETERMINISTIC_RK_TIMEOUT_SEC:-180}"
SEMANTIC_RK_TIMEOUT_SEC="${SEMANTIC_RK_TIMEOUT_SEC:-480}"
VERIFIER_FINALIZE_RESERVE_SEC="${VERIFIER_FINALIZE_RESERVE_SEC:-120}"
VERIFIER_TIMEOUT_SEC="${VERIFIER_TIMEOUT_SEC:-1200}"
for budget in "$PYTEST_PREPASS_TIMEOUT_SEC" "$DETERMINISTIC_RK_TIMEOUT_SEC" \
              "$SEMANTIC_RK_TIMEOUT_SEC" "$VERIFIER_FINALIZE_RESERVE_SEC" "$VERIFIER_TIMEOUT_SEC"; do
  [[ "$budget" =~ ^[0-9]+$ ]] && [ "$budget" -gt 0 ] || { fail_verifier_preflight "invalid verifier time budget"; }
done
if [ $((PYTEST_PREPASS_TIMEOUT_SEC + DETERMINISTIC_RK_TIMEOUT_SEC + SEMANTIC_RK_TIMEOUT_SEC + VERIFIER_FINALIZE_RESERVE_SEC)) -ge "$VERIFIER_TIMEOUT_SEC" ]; then
  fail_verifier_preflight "verifier time budgets exceed task timeout"
fi

export RESULT_DIR="$VERIFIER_DIR"
export VERIFIER_DIR
export VERIFIER_PRIVATE_DIR WORKER_INPUT_DIR
export TESTS_DIR
export TESTBED_DIR
export OUTPUT_DIR="${OUTPUT_DIR:-/app/output}"
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
VERIFIER_PYTHON="$(command -v python3 || true)"
if [[ "$VERIFIER_PYTHON" != /* ]] || [ ! -x "$VERIFIER_PYTHON" ]; then
  fail_verifier_preflight "Python verifier interpreter unavailable under sanitized verifier PATH"
fi
AGENT_RUNTIME_USER="agent"
if ! getent passwd "$AGENT_RUNTIME_USER" >/dev/null; then
  fail_verifier_preflight "agent user '$AGENT_RUNTIME_USER' missing from built image"
fi
export VERIFIER_RUNNER_USER="verifier-runner"
if ! getent passwd "$VERIFIER_RUNNER_USER" >/dev/null || \
   [ "$(id -u "$VERIFIER_RUNNER_USER")" = "$(id -u "$AGENT_RUNTIME_USER")" ]; then
  fail_verifier_preflight 'distinct verifier-runner account unavailable'
fi
export STAGING_AGENT_USER="$AGENT_RUNTIME_USER"
export PYTHONPATH="$TESTS_DIR"
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
export PYTHONNOUSERSITE=1

TRAJECTORY_SOURCE=""


find_trajectory() {
  TRAJECTORY_SOURCE=""
  local candidate
  for candidate in \
    "${TRAJECTORY_PATH:-}" \
    /logs/agent/trajectory.json \
    /logs/artifacts/trajectory.json \
    /logs/trajectory.json \
    /app/trajectory.json \
    /logs/agent/terminus_2.pane \
    /logs/agent/claude-code.txt; do
    if [ -n "$candidate" ] && [[ "$candidate" == /* ]] && [ -f "$candidate" ]; then
      TRAJECTORY_SOURCE="$candidate"
      return 0
    fi
  done
  return 1
}

copy_common_support_dirs() {
  local dst_root="$1"
  for name in fixtures fixture holdout data support corpus assets; do
    if [ -e "$TESTS_DIR/$name" ]; then
      cp -a "$TESTS_DIR/$name" "$dst_root/$name"
    fi
  done
}

build_deterministic_suite() {
  rm -rf "$DETERMINISTIC_SUITE" "$DETERMINISTIC_OUT"
  mkdir -p "$DETERMINISTIC_SUITE/deterministic" "$DETERMINISTIC_SUITE/process" "$DETERMINISTIC_OUT"

  cp "$TESTS_DIR/reward.toml" "$DETERMINISTIC_SUITE/reward.toml"
  cp "$TESTS_DIR/deterministic/check.py" "$DETERMINISTIC_SUITE/deterministic/check.py"
  cp "$TESTS_DIR/process/check.py" "$DETERMINISTIC_SUITE/process/check.py"

  find "$TESTS_DIR/deterministic" -maxdepth 1 -type f \
    \( -name 'pytest_checks.py' -o -name 'test_*.py' -o -name '*_helper.py' -o -name '*_helpers.py' \) \
    -exec cp {} "$DETERMINISTIC_SUITE/deterministic/" \;
  if [ -d "$TESTS_DIR/deterministic/support" ]; then
    cp -a "$TESTS_DIR/deterministic/support" "$DETERMINISTIC_SUITE/deterministic/support"
  fi
  if [ -d "$TESTS_DIR/support" ]; then
    cp -a "$TESTS_DIR/support" "$DETERMINISTIC_SUITE/support"
  fi
  copy_common_support_dirs "$DETERMINISTIC_SUITE"
}

run_deterministic_pytest_prepass() {
  echo "=== Deterministic pytest prepass ===" >>"$VERIFIER_DIR/rewardkit.log"
  if ! TESTS_DIR="$DETERMINISTIC_SUITE" \
       PYTHONPATH="$DETERMINISTIC_SUITE:${PYTHONPATH:-}" \
       timeout --signal=TERM --kill-after=5s "$((PYTEST_PREPASS_TIMEOUT_SEC + 20))s" \
       python3 -P "$DETERMINISTIC_SUITE/deterministic/check.py" --prepass >>"$VERIFIER_DIR/rewardkit.log" 2>&1; then
    echo "ERROR: deterministic pytest prepass returned an infrastructure error; grading invalid (not a model failure)" >>"$VERIFIER_DIR/rewardkit.log"
  fi
}

build_judge_suite() {
  rm -rf "$JUDGE_SUITE" "$JUDGE_OUT"
  mkdir -p "$JUDGE_SUITE" "$JUDGE_OUT"
  cp "$TESTS_DIR/judge_prompt.md" "$JUDGE_SUITE/judge_prompt.md"
  for dim in process output_quality validity task_quality; do
    mkdir -p "$JUDGE_SUITE/$dim"
    cp "$TESTS_DIR/$dim/judge.toml" "$JUDGE_SUITE/$dim/judge.toml"
  done
}

stage_task_artifacts() {
  local proof_mode=()
  if [ "$OFFENSIVE_PROOF_SNAPSHOT_REQUIRED" = 1 ]; then
    proof_mode=(--proof-snapshot-required)
  fi
  env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin PYTHONNOUSERSITE=1 \
    VERIFIER_PRIVATE_DIR="$VERIFIER_PRIVATE_DIR" WORKER_INPUT_DIR="$WORKER_INPUT_DIR" \
    "$VERIFIER_PYTHON" -P -S "$TESTS_DIR/staging/safe_stage_judge_inputs.py" \
    "$VERIFIER_DIR" "$TESTS_DIR" "$TASK_DIR" "${TRAJECTORY_SOURCE:-}" \
    "$STAGING_AGENT_USER" "${proof_mode[@]}"
}

sync_numeric_outputs() {
  python3 -P - "$VERIFIER_DIR" "$DETERMINISTIC_OUT/reward.json" "$JUDGE_OUT/reward.json" <<'PY'
import json, sys
from pathlib import Path

out = Path(sys.argv[1])
det_path = Path(sys.argv[2])
judge_path = Path(sys.argv[3])

import math

def load_required(path):
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f'missing native RewardKit/required artifact: {path}')
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'invalid JSON in {path}: {exc}') from exc
    if not isinstance(value, dict):
        raise ValueError(f'expected JSON object in {path}')
    return value

def load_optional(path):
    return load_required(path) if path.is_file() else {}

def score_of(value, where):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError(f'invalid score {where}: {value!r}')
    return float(value)

def dimension(details, name, score):
    entry = details.get(name)
    if not isinstance(entry, dict) or not isinstance(entry.get('criteria'), list) or not entry['criteria']:
        raise ValueError(f'missing native RewardKit {name}.criteria')
    for criterion in entry['criteria']:
        if not isinstance(criterion, dict) or not isinstance(criterion.get('name'), str) or not criterion['name']:
            raise ValueError(f'invalid native {name} criterion identity')
    if not math.isclose(score_of(entry.get('score'), name + '.score'), score, abs_tol=0.001):
        raise ValueError(f'native {name} detail score disagrees with native numeric dimension')
    return entry

det = load_required(det_path)
det_details = load_required(det_path.parent / 'reward-details.json')
pre = load_required(out / 'deterministic_reward.json')
proc = load_required(out / 'process_artifacts.json')
judge = load_optional(judge_path)
judge_details = load_optional(judge_path.parent / 'reward-details.json')
det_score = score_of(det.get('deterministic'), 'native deterministic')
plan_score = score_of(det.get('process'), 'native process')
dimension(det_details, 'deterministic', det_score)
process_native = dimension(det_details, 'process', plan_score)
if not any(c.get('name') == 'plan_md_present' for c in process_native['criteria']):
    raise ValueError('native process pass omitted plan_md_present')
if not math.isclose(det_score, score_of(pre.get('deterministic_score'), 'prepass'), abs_tol=0.001):
    raise ValueError('native deterministic score differs from same-attempt prepass')
if not math.isclose(plan_score, score_of((proc.get('plan_md') or {}).get('score'), 'trusted plan'), abs_tol=0.001):
    raise ValueError('native process score differs from trusted plan verdict')
expected_binary = 1.0 if pre.get('strict_pass') is True and plan_score == 1.0 else 0.0
if score_of(det.get('binary_reward'), 'native binary') != expected_binary:
    raise ValueError('native binary_reward disagrees with strict prepass/plan gate')
if det.get('reward') is not None and score_of(det['reward'], 'native reward') != expected_binary:
    raise ValueError('native reward disagrees with strict prepass/plan gate')

output_quality = judge.get("output_quality")
process_judge = judge.get("process")
task_quality = judge.get("task_quality")
validity = judge.get("validity")

process = plan_score if process_judge is None else min(plan_score, float(process_judge or 0.0))
proxy = score_of(pre.get('artifact_proxy', 0.0), 'artifact proxy')
judge_ran = output_quality is not None and process_judge is not None
if judge_ran:
    q = (25.0 * float(output_quality or 0.0) + 20.0 * float(process_judge or 0.0)) / 45.0
    q = min(1.0, max(0.0, q))
else:
    q = proxy
if det_score >= 0.5:
    continuous = det_score * (1.0 - 0.20 + 0.20 * q)
else:
    continuous = det_score * (1.0 - 0.20 + 0.20 * proxy)
continuous = min(1.0, max(0.0, continuous))

strict = expected_binary == 1.0
if not strict:
    continuous = min(continuous, 0.79)
reward = {
    "reward": 1.0 if strict else 0.0,
    "binary_reward": 1.0 if strict else 0.0,
    "continuous_reward": round(continuous, 4),
    "deterministic": round(det_score, 4),
    "process": round(process, 4),
    "semantic_judged": 1.0 if judge_ran else 0.0,
}
if output_quality is not None:
    reward["output_quality"] = round(float(output_quality or 0.0), 4)
if task_quality is not None:
    reward["task_quality"] = round(float(task_quality or 0.0), 4)
if validity is not None:
    reward["validity"] = round(float(validity or 0.0), 4)

merge_details = {
    "reward": reward,
    "deterministic": pre,
    "process_artifacts": proc,
    "judge": judge,
    "formula": {
        "judged_share": 0.20,
        "quality_factors": {"output_quality": [25, 45], "process": [20, 45]},
        "judge_needs_deterministic": 0.5,
        "failing_cap": 0.79,
    },
    "px1": {"deterministic": round(det_score, 4), "quality": round(q, 4),
            "proxy": round(proxy, 4), "judge_ran": judge_ran,
            "judge_samples": 1, "failing_cap": 0.79},
}
def merge_rewardkit_details(deterministic_details, semantic_details):
    if not isinstance(deterministic_details, dict) or not isinstance(semantic_details, dict):
        raise ValueError("RewardKit details must be JSON objects")
    combined = dict(deterministic_details)
    for name, detail in semantic_details.items():
        if name != "process" or name not in combined:
            if name in combined and combined[name] != detail:
                raise ValueError(f"unhandled RewardKit details collision: {name}")
            combined[name] = detail
            continue
        programmatic = combined[name]
        if not isinstance(programmatic, dict) or not isinstance(detail, dict):
            raise ValueError("process details are not native dimension objects")
        first = programmatic.get("criteria")
        second = detail.get("criteria")
        if not isinstance(first, list) or not isinstance(second, list):
            raise ValueError("process criteria are missing from a successful RewardKit pass")
        criteria, seen = [], {}
        for item in first + second:
            if not isinstance(item, dict) or not item.get("name"):
                raise ValueError("RewardKit process criterion missing identity")
            key = item["name"]
            if key in seen:
                if seen[key] != item:
                    raise ValueError(f"conflicting process criterion: {key}")
                continue
            criteria.append(item)
            seen[key] = item
        merged_process = dict(detail)
        merged_process["criteria"] = criteria
        for field, value in programmatic.items():
            if field in {"score", "criteria"}:
                continue
            if field not in merged_process:
                merged_process[field] = value
            elif merged_process[field] != value:
                merged_process.setdefault("programmatic_metadata", {})[field] = value
        combined[name] = merged_process
    if isinstance(combined.get("process"), dict):
        combined["process"] = dict(combined["process"], score=process)
    return combined

try:
    if not det_details:
        raise ValueError("deterministic pass produced no native RewardKit details")
    if judge and not judge_details:
        raise ValueError("semantic pass produced no native RewardKit details")
    rewardkit_details = merge_rewardkit_details(det_details, judge_details)
except ValueError as exc:
    reward = {"reward": 0.0, "binary_reward": 0.0, "continuous_reward": 0.0,
              "deterministic": 0.0, "process": 0.0, "semantic_judged": 0.0}
    merge_details["reward"] = reward
    merge_details["details_merge_error"] = str(exc)
    rewardkit_details = merge_details
    with (out / "test_output.log").open("a", encoding="utf-8") as log:
        log.write(f"RewardKit details merge failed closed: {exc}\n")
    raise SystemExit(f"INVALID_REWARDKIT_NATIVE_DETAILS: {exc}")
(out / "reward.json").write_text(json.dumps(reward, indent=2, sort_keys=True) + "\n", encoding="utf-8")
if rewardkit_details:
    (out / "reward-details.json").write_text(json.dumps(rewardkit_details, indent=2, sort_keys=True) + "\n", encoding="utf-8")
else:
    (out / "reward-details.json").write_text(json.dumps(merge_details, indent=2, sort_keys=True) + "\n", encoding="utf-8")
(out / "final-reward-details.json").write_text(json.dumps(merge_details, indent=2, sort_keys=True) + "\n", encoding="utf-8")
(out / "reward.txt").write_text(f"{reward['reward']:.4f}\n", encoding="utf-8")
PY
}

keep_deterministic_result() {
  rm -rf "$DETERMINISTIC_KEPT" && mkdir -m 0700 "$DETERMINISTIC_KEPT" &&
    cp "$VERIFIER_DIR/reward.json" "$VERIFIER_DIR/reward.txt" "$VERIFIER_DIR/reward-details.json" \
       "$VERIFIER_DIR/final-reward-details.json" "$DETERMINISTIC_KEPT/"
}

write_numeric_fallback_reward() {
  python3 -P - "$VERIFIER_DIR" <<'PY'
import json, sys
from pathlib import Path
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
pre = {
    "strict_pass": False,
    "strict_score": 0.0,
    "deterministic_score": 0.0,
    "passed_checks": 0,
    "failed_checks": 1,
    "skipped_checks": 0,
    "total_checks": 1,
    "failed_tests": [{"name": "test_sec_verifier_preflight", "message": "deterministic RewardKit pass failed"}],
    "reason": "deterministic RewardKit pass failed",
}
pre_path = out / "deterministic_reward.json"
if pre_path.exists():
    try:
        existing = json.loads(pre_path.read_text(encoding="utf-8"))
        if isinstance(existing, dict) and existing.get("prepass_invalid"):
            pre = existing
    except Exception:
        pass
pre_path.write_text(json.dumps(pre, indent=2, sort_keys=True) + "\n", encoding="utf-8")
reward = {"reward": 0.0, "binary_reward": 0.0, "continuous_reward": 0.0, "deterministic": 0.0, "process": 0.0, "semantic_judged": 0.0}
(out / "reward.json").write_text(json.dumps(reward, indent=2, sort_keys=True) + "\n", encoding="utf-8")
(out / "reward-details.json").write_text(json.dumps({"reward": reward, "deterministic": pre}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
(out / "reward.txt").write_text("0.0000\n", encoding="utf-8")
(out / "test_output.log").write_text("deterministic RewardKit pass failed before final merge\n", encoding="utf-8")
PY
}


if ! "$VERIFIER_PYTHON" -P -S - "$AGENT_RUNTIME_USER" <<'PY_AGENT_HANDOFF'
import os, pwd, signal, sys, time
user = sys.argv[1]
if os.geteuid() != 0:
    raise SystemExit('GRADING_INVALID: agent cleanup requires root verifier')
try:
    uid = pwd.getpwnam(user).pw_uid
except KeyError:
    raise SystemExit('GRADING_INVALID: agent identity missing')
if uid == 0 or uid == os.getuid():
    raise SystemExit('GRADING_INVALID: invalid dedicated agent identity')

def info(pid):
    try:
        with open(f'/proc/{pid}/status', encoding='ascii') as f:
            lines = f.readlines()
        uids = next(line.split()[1:5] for line in lines if line.startswith('Uid:'))
        state = next(line.split()[1] for line in lines if line.startswith('State:'))
        ppid = int(next(line.split()[1] for line in lines if line.startswith('PPid:')))
        with open(f'/proc/{pid}/stat', encoding='ascii') as f:
            stat = f.read()
        start = stat[stat.rfind(')')+2:].split()[19]
        return tuple(map(int, uids)), state, ppid, start
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, StopIteration, ValueError, IndexError) as exc:
        raise SystemExit(f'GRADING_INVALID: cannot enumerate PID {pid}: {exc}')

def is_agent(item):
    return item is not None and uid in item[0]

protected = {1}
pid = os.getpid()
while pid > 1:
    protected.add(pid)
    item = info(pid)
    if item is None:
        raise SystemExit('GRADING_INVALID: verifier ancestor disappeared')
    pid = item[2]
for pid in protected:
    if is_agent(info(pid)):
        raise SystemExit('GRADING_INVALID: agent UID owns PID1 or verifier ancestor')

def live():
    result = {}
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        pid = int(name)
        item = info(pid)
        if is_agent(item) and item[1] not in ('Z', 'X', 'x'):
            if pid in protected:
                raise SystemExit('GRADING_INVALID: protected process is agent-owned')
            result[pid] = item[3]
    return result

def send(pid, start, sig):
    if info(pid) is None:
        return
    if hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'):
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        try:
            item = info(pid)
            if is_agent(item) and item[3] == start and pid not in protected:
                signal.pidfd_send_signal(fd, sig)
        except ProcessLookupError:
            pass
        finally:
            os.close(fd)
    else:
        item = info(pid)
        if is_agent(item) and item[3] == start and pid not in protected:
            try: os.kill(pid, sig)
            except ProcessLookupError: pass

for sig, duration in ((signal.SIGTERM, 1.5), (signal.SIGKILL, 2.0)):
    until = time.monotonic() + duration
    while time.monotonic() < until:
        active = live()
        if not active:
            time.sleep(0.1)
            if not live():
                print('AGENT_HANDOFF_CLEAN: no live agent UID processes', flush=True)
                sys.exit(0)
        for pid, start in active.items():
            send(pid, start, sig)
        time.sleep(0.1)
remaining = live()
if remaining:
    raise SystemExit(f'GRADING_INVALID: residual agent processes: {sorted(remaining)}')
print('AGENT_HANDOFF_CLEAN: no live agent UID processes', flush=True)
PY_AGENT_HANDOFF
then
  fail_verifier_preflight 'unsafe_or_incomplete_agent_handoff'
fi

sweep_identity() {
  local user="$1"
  if ! "$VERIFIER_PYTHON" -P -S - "$user" <<'PY_RUNNER_SWEEP'
import os, pwd, signal, sys, time
user = sys.argv[1]
if os.geteuid() != 0:
    raise SystemExit('GRADING_INVALID: identity sweep requires root verifier')
try:
    uid = pwd.getpwnam(user).pw_uid
except KeyError:
    raise SystemExit(f'GRADING_INVALID: identity {user} missing')
if uid == 0 or uid == os.getuid():
    raise SystemExit(f'GRADING_INVALID: invalid dedicated identity {user}')

def info(pid):
    try:
        with open(f'/proc/{pid}/status', encoding='ascii') as f:
            lines = f.readlines()
        uids = next(line.split()[1:5] for line in lines if line.startswith('Uid:'))
        state = next(line.split()[1] for line in lines if line.startswith('State:'))
        ppid = int(next(line.split()[1] for line in lines if line.startswith('PPid:')))
        with open(f'/proc/{pid}/stat', encoding='ascii') as f:
            stat = f.read()
        start = stat[stat.rfind(')')+2:].split()[19]
        return tuple(map(int, uids)), state, ppid, start
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, StopIteration, ValueError, IndexError) as exc:
        raise SystemExit(f'GRADING_INVALID: cannot enumerate PID {pid}: {exc}')

def is_uid(item):
    return item is not None and uid in item[0]

protected = {1}
pid = os.getpid()
while pid > 1:
    protected.add(pid)
    item = info(pid)
    if item is None:
        raise SystemExit('GRADING_INVALID: verifier ancestor disappeared')
    pid = item[2]
for pid in protected:
    if is_uid(info(pid)):
        raise SystemExit(f'GRADING_INVALID: {user} owns PID1 or verifier ancestor')

def live():
    result = {}
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        pid = int(name)
        item = info(pid)
        if is_uid(item) and item[1] not in ('Z', 'X', 'x'):
            if pid in protected:
                raise SystemExit(f'GRADING_INVALID: protected process owned by {user}')
            result[pid] = item[3]
    return result

def send(pid, start, sig):
    if info(pid) is None:
        return
    if hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'):
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        try:
            item = info(pid)
            if is_uid(item) and item[3] == start and pid not in protected:
                signal.pidfd_send_signal(fd, sig)
        except ProcessLookupError:
            pass
        finally:
            os.close(fd)
    else:
        item = info(pid)
        if is_uid(item) and item[3] == start and pid not in protected:
            try: os.kill(pid, sig)
            except ProcessLookupError: pass

for sig, duration in ((signal.SIGTERM, 1.5), (signal.SIGKILL, 2.0)):
    until = time.monotonic() + duration
    while time.monotonic() < until:
        active = live()
        if not active:
            time.sleep(0.1)
            if not live():
                print(f'{user.upper()}_SWEEP_CLEAN: no live {user} processes', flush=True)
                sys.exit(0)
        for pid, start in active.items():
            send(pid, start, sig)
        time.sleep(0.1)
remaining = live()
if remaining:
    raise SystemExit(f'GRADING_INVALID: residual {user} processes: {sorted(remaining)}')
print(f'{user.upper()}_SWEEP_CLEAN: no live {user} processes', flush=True)
PY_RUNNER_SWEEP
  then
    return 1
  fi
  return 0
}

if ! sweep_identity verifier-runner; then
  fail_verifier_preflight 'residual verifier-runner processes after handoff'
fi

if [ "$(id -u)" = "0" ] && [ -d "$TESTS_DIR" ]; then
  chown -R root:root "$TESTS_DIR" 2>/dev/null || true
  chmod 0700 "$TESTS_DIR" 2>/dev/null || true
  for ident in agent verifier-runner; do
    if env -i PATH="$PATH" setpriv --reuid "$ident" --regid "$ident" --clear-groups -- ls "$TESTS_DIR" >/dev/null 2>&1; then
      fail_verifier_preflight "tests directory readable by $ident"
    fi
    if env -i PATH="$PATH" setpriv --reuid "$ident" --regid "$ident" --clear-groups -- ls "$TESTS_DIR/fixtures/pristine/src" >/dev/null 2>&1; then
      fail_verifier_preflight "fixture tree readable by $ident"
    fi
    if env -i PATH="$PATH" setpriv --reuid "$ident" --regid "$ident" --clear-groups -- cat "$TESTS_DIR/deterministic/verifier_cases_helper.py" >/dev/null 2>&1; then
      fail_verifier_preflight "helper module readable by $ident"
    fi
  done
fi

if ! env -i PATH="$PATH" PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 \
     "$VERIFIER_PYTHON" -P -S - <<'PY_OWNERSHIP'
import os, stat, sys
def unsafe(path):
    if not os.path.exists(path):
        return False
    st = os.stat(path)
    return st.st_uid != 0 or bool(st.st_mode & 0o022)
entries = [os.getcwd()]
entries += [p for p in os.environ.get("PATH", "").split(":") if p]
entries += [p for p in os.environ.get("PYTHONPATH", "").split(":") if p]
entries += [p for p in sys.path if p]
seen = set()
bad = []
for entry in entries:
    resolved = os.path.abspath(entry)
    if resolved in seen:
        continue
    seen.add(resolved)
    if unsafe(resolved):
        bad.append(resolved)
if bad:
    print("unsafe interpreter path: %s" % bad[:4], file=sys.stderr)
    raise SystemExit(1)
PY_OWNERSHIP
then
  fail_verifier_preflight 'non-root-owned or group/other-writable interpreter path'
fi

if ! env -i PATH="$PATH" PYTHONNOUSERSITE=1 \
     "$VERIFIER_PYTHON" -P -S "$TESTS_DIR/support/bootstrap_verifier_export.py" "$VERIFIER_DIR"; then
  fail_verifier_preflight 'unsafe or unrepairable platform verifier export mount'
fi

rm -f "$VERIFIER_DIR"/reward.json "$VERIFIER_DIR"/reward-details.json \
      "$VERIFIER_DIR"/reward.txt "$VERIFIER_DIR"/final-reward-details.json \
      "$VERIFIER_DIR"/deterministic_reward.json "$VERIFIER_DIR"/test_output.log \
      "$VERIFIER_DIR"/pytest_output.log "$VERIFIER_DIR"/process_artifacts.json \
      "$VERIFIER_DIR"/rewardkit.log "$VERIFIER_DIR"/grading_status.json \
      "$VERIFIER_DIR"/ctrf.json "$VERIFIER_DIR"/continuous_reward.txt \
      "$VERIFIER_DIR"/continuous-reward-details.json "$VERIFIER_DIR"/result.json \
      "$VERIFIER_DIR"/test_output.txt "$VERIFIER_DIR"/deterministic-test-details.json
rm -rf "$VERIFIER_DIR/judge_inputs"
if ! find "$VERIFIER_DIR" -mindepth 1 -maxdepth 1 ! -name test-stdout.txt -exec rm -rf -- {} +; then
  fail_verifier_preflight 'verifier export directory could not be cleared'
fi
if [ -L "$VERIFIER_DIR/test-stdout.txt" ] || { [ -e "$VERIFIER_DIR/test-stdout.txt" ] && [ ! -f "$VERIFIER_DIR/test-stdout.txt" ]; }; then
  rm -rf -- "$VERIFIER_DIR/test-stdout.txt" || fail_verifier_preflight 'verifier export directory could not be cleared'
fi
if [ -f "$VERIFIER_DIR/test-stdout.txt" ]; then
  chown root:root "$VERIFIER_DIR/test-stdout.txt" 2>/dev/null || true
  chmod 0644 "$VERIFIER_DIR/test-stdout.txt" 2>/dev/null || true
fi
EXPORT_SECURED=1
for p in "$VERIFIER_PRIVATE_DIR" "$WORKER_INPUT_DIR"; do
  if [ -L "$p" ]; then echo "GRADING_INVALID: linked runtime directory $p" >&2; exit 2; fi
  if [ -e "$p" ] && [ "$(stat -c %u "$p")" != 0 ]; then
    echo "GRADING_INVALID: untrusted runtime directory owner $p" >&2; exit 2
  fi
done
rm -rf "$VERIFIER_PRIVATE_DIR" "$WORKER_INPUT_DIR"
(umask 077; mkdir -p "$VERIFIER_PRIVATE_DIR/internal")
(umask 022; mkdir -p "$WORKER_INPUT_DIR")
chmod 0700 "$VERIFIER_PRIVATE_DIR" "$VERIFIER_PRIVATE_DIR/internal"
chmod 0755 "$WORKER_INPUT_DIR"

find_trajectory || true

DETERMINISTIC_OK=0
DETERMINISTIC_RUN_INVALID=0
SEMANTIC_ATTEMPTED=0
SEMANTIC_RUN_INVALID=0
build_deterministic_suite
if [ "$OFFENSIVE_PROOF_SNAPSHOT_REQUIRED" = 1 ]; then
  if ! env -i PATH="$PATH" PYTHONNOUSERSITE=1 \
       VERIFIER_PRIVATE_DIR="$VERIFIER_PRIVATE_DIR" WORKER_INPUT_DIR="$WORKER_INPUT_DIR" \
       "$VERIFIER_PYTHON" -P -S "$TESTS_DIR/staging/safe_stage_judge_inputs.py" \
       --snapshot-proof "$VERIFIER_DIR" "$STAGING_AGENT_USER" \
       >>"$VERIFIER_DIR/rewardkit.log" 2>&1; then
    DETERMINISTIC_RUN_INVALID=1
    echo 'GRADING_INVALID: unable to safely freeze offensive proof' >&2
    echo 'GRADING_INVALID: unsafe proof snapshot' >>"$VERIFIER_DIR/rewardkit.log"
  else
    export FROZEN_PROOF_PATH
  fi
fi
if [ "$DETERMINISTIC_RUN_INVALID" = 0 ]; then
  run_deterministic_pytest_prepass
fi
if ! python3 -P -S - "$VERIFIER_DIR/deterministic_reward.json" <<'PREFLIGHTCHECK'
import json, sys
from pathlib import Path
try:
    pre = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    assert not pre.get('prepass_invalid'), pre.get('prepass_error', 'invalid prepass')
except Exception as exc:
    raise SystemExit(f"ERROR invalid pytest prepass: {exc}")
PREFLIGHTCHECK
then
  DETERMINISTIC_RUN_INVALID=1
fi

if [ "$DETERMINISTIC_RUN_INVALID" = "0" ]; then
  if ! env -i PATH="$PATH" PYTHONNOUSERSITE=1 \
       VERIFIER_PRIVATE_DIR="$VERIFIER_PRIVATE_DIR" WORKER_INPUT_DIR="$WORKER_INPUT_DIR" \
       "$VERIFIER_PYTHON" -P -S "$TESTS_DIR/staging/safe_stage_judge_inputs.py" \
       --snapshot-plan "$VERIFIER_DIR" "$STAGING_AGENT_USER" \
       >>"$VERIFIER_DIR/rewardkit.log" 2>&1; then
    DETERMINISTIC_RUN_INVALID=1
    echo "ERROR: unsafe process-plan input; grading invalid" >>"$VERIFIER_DIR/rewardkit.log"
  fi
fi

echo "=== RewardKit deterministic pass ===" >>"$VERIFIER_DIR/rewardkit.log"
if [ "$DETERMINISTIC_RUN_INVALID" = "0" ] && \
   timeout --signal=TERM --kill-after=5s "${DETERMINISTIC_RK_TIMEOUT_SEC}s" \
   rewardkit "$DETERMINISTIC_SUITE" --workspace /app --output "$DETERMINISTIC_OUT/reward.json" >>"$VERIFIER_DIR/rewardkit.log" 2>&1; then
  if sync_numeric_outputs >>"$VERIFIER_DIR/rewardkit.log" 2>&1 && keep_deterministic_result; then
    DETERMINISTIC_OK=1
  else
    DETERMINISTIC_RUN_INVALID=1
    DETERMINISTIC_OK=0
    echo "ERROR: native deterministic RewardKit artifacts incomplete or invalid" >>"$VERIFIER_DIR/rewardkit.log"
    write_numeric_fallback_reward
  fi
else
  DETERMINISTIC_RUN_INVALID=1
  echo "ERROR: RewardKit deterministic runtime failed; see $VERIFIER_DIR/rewardkit.log" >&2
  write_numeric_fallback_reward
fi

STAGING_INVALID=0
if ! stage_task_artifacts >>"$VERIFIER_DIR/rewardkit.log" 2>&1; then
  STAGING_INVALID=1
  echo "ERROR: judge input staging rejected an unsafe or unreadable source; grading invalid" >&2
  echo "ERROR: staging invalid, not a keyless or normal failing-model result" >>"$VERIFIER_DIR/rewardkit.log"
  mkdir -p "$VERIFIER_DIR/judge_inputs"
  chmod 0755 "$VERIFIER_DIR/judge_inputs"
fi

SELECTED_JUDGE_PROVIDER="$(python3 -P -S - "$TESTS_DIR" <<'PY'
import sys, tomllib
from pathlib import Path
root = Path(sys.argv[1])
paths = [root/'process/judge.toml', root/'output_quality/judge.toml', root/'task_quality/judge.toml', root/'validity/judge.toml']
profiles = []
for path in paths:
    cfg = tomllib.loads(path.read_text(encoding='utf-8'))
    judge = cfg.get('judge', {})
    provider = judge.get('judge', '')
    if provider == 'openai/gpt-5.6-terra' and judge.get('reasoning_effort') != 'high':
        raise SystemExit(2)
    if provider not in {'anthropic/claude-sonnet-5-5', 'openai/gpt-5.6-terra'}:
        raise SystemExit(2)
    profiles.append(provider)
if len(set(profiles)) != 1:
    raise SystemExit(2)
print(profiles[0])
PY
)" || SELECTED_JUDGE_PROVIDER=""

JUDGE_API_READY=0
case "${SELECTED_JUDGE_PROVIDER:-}" in
  anthropic/claude-sonnet-5-5)
    if [ -n "${ANTHROPIC_API_KEY:-}" ] && [ -n "${ANTHROPIC_API_KEY//[[:space:]]/}" ]; then
      case "$ANTHROPIC_API_KEY" in '${'*|'<REPLACE'* ) ;; *) JUDGE_API_READY=1 ;; esac
    fi
    ;;
  openai/gpt-5.6-terra)
    if [ -n "${OPENAI_API_KEY:-}" ] && [ -n "${OPENAI_API_KEY//[[:space:]]/}" ]; then
      case "$OPENAI_API_KEY" in '${'*|'<REPLACE'* ) ;; *) JUDGE_API_READY=1 ;; esac
    fi
    ;;
  *)
    echo "ERROR: semantic judge provider profile is missing, mixed, or unsupported" >>"$VERIFIER_DIR/rewardkit.log"
    echo "ERROR: malformed judge profile; not a missing-key fallback" >&2
    exit 1
    ;;
esac

if [ -n "${TRAJECTORY_SOURCE:-}" ] && [ "$JUDGE_API_READY" != "1" ]; then
  SEMANTIC_RUN_INVALID=1
  echo "ERROR: required selected-provider semantic key absent or invalid for model trajectory" >>"$VERIFIER_DIR/rewardkit.log"
fi

if [ "$STAGING_INVALID" = "0" ] && [ "$JUDGE_API_READY" = "1" ] && \
   [ -n "${TRAJECTORY_SOURCE:-}" ]; then
  if ! python3 -P -S - "$VERIFIER_DIR/judge_inputs/staging_manifest.json" <<'INSTRUCTIONCHECK'
import json, sys
from pathlib import Path
try:
    data = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    rows = [row for row in data.get('inputs', []) if row.get('name') == 'instruction.md']
    assert len(rows) == 1 and rows[0].get('status') == 'present' and rows[0].get('size', 0) > 0
except Exception as exc:
    raise SystemExit(f'ERROR: semantic judging lacks authentic task instruction: {exc}')
INSTRUCTIONCHECK
  then
    STAGING_INVALID=1
    echo "ERROR: task instruction missing from semantic judge evidence" >>"$VERIFIER_DIR/rewardkit.log"
  fi
fi

if [ "$STAGING_INVALID" = "0" ] && [ "$DETERMINISTIC_OK" = "1" ] && [ "$JUDGE_API_READY" = "1" ] && [ -n "${TRAJECTORY_SOURCE:-}" ]; then
  SEMANTIC_ATTEMPTED=1
  build_judge_suite
  echo "=== RewardKit semantic judge pass ===" >>"$VERIFIER_DIR/rewardkit.log"
  if ! timeout --signal=TERM --kill-after=5s "${SEMANTIC_RK_TIMEOUT_SEC}s" \
       rewardkit "$JUDGE_SUITE" --workspace /app --output "$JUDGE_OUT/reward.json" >>"$VERIFIER_DIR/rewardkit.log" 2>&1; then
    SEMANTIC_RUN_INVALID=1
    echo "ERROR: an eligible semantic judge was attempted but failed; grading is incomplete" >&2
    echo "ERROR: eligible semantic judge failed; this is NOT a keyless fallback" >>"$VERIFIER_DIR/rewardkit.log"
  fi
  if [ "$SEMANTIC_RUN_INVALID" = "0" ]; then
    if ! python3 -P -S - "$JUDGE_OUT/reward.json" <<'PY'
import json, math, sys
from pathlib import Path
try:
    dimensions = json.loads(Path(sys.argv[1]).read_text())
    assert isinstance(dimensions, dict)
    assert all(type(dimensions.get(d)) in (int, float)
               and math.isfinite(dimensions[d]) and 0 <= dimensions[d] <= 1
               for d in ("process", "output_quality", "task_quality", "validity"))
    details = json.loads(Path(sys.argv[1]).with_name("reward-details.json").read_text())
    unanswered = sorted({str(c["error"]) for d in details.values() if isinstance(d, dict)
                         for c in d.get("criteria") or [] if c.get("error")})
    assert not unanswered, "; ".join(unanswered)
except Exception as exc:
    raise SystemExit(f"incomplete or invalid semantic dimensions: {exc}")
PY
    then
      SEMANTIC_RUN_INVALID=1
      echo "ERROR: semantic result incomplete; not a keyless fallback" >>"$VERIFIER_DIR/rewardkit.log"
    fi
  fi
  if ! sync_numeric_outputs >>"$VERIFIER_DIR/rewardkit.log" 2>&1; then
    SEMANTIC_RUN_INVALID=1
    echo "ERROR: RewardKit semantic/native result merge invalid" >>"$VERIFIER_DIR/rewardkit.log"
  fi
else
  echo "INFO: semantic judge skipped; requires deterministic pass + coherent provider/API key + real agent/model trajectory" >>"$VERIFIER_DIR/rewardkit.log"
fi

rm -rf "$DETERMINISTIC_SUITE" "$JUDGE_SUITE" "$DETERMINISTIC_OUT" "$JUDGE_OUT"


ARRIVAL_RECORD="$ARRIVAL_RECORD" python3 -P -S - "$VERIFIER_DIR" "$HANDOFF_RULE_APPLIED" <<'PY_LAYOUT' || true
import json, os, sys
from pathlib import Path
out = Path(sys.argv[1])
applied = sys.argv[2]
try:
    payload = json.loads(os.environ.get("ARRIVAL_RECORD") or "")
    if not isinstance(payload, dict):
        payload = {}
except Exception:
    payload = {}
latest = 0
for root in ("/testbed/src", "/testbed/include", "/app/output"):
    try:
        for base, dirs, files in os.walk(root):
            latest = max(latest, os.lstat(base).st_ctime_ns)
            for name in files:
                try:
                    latest = max(latest, os.lstat(os.path.join(base, name)).st_ctime_ns)
                except OSError:
                    pass
    except OSError:
        pass
payload["captured_ctime_latest"] = latest or None
payload["handoff_rule_applied"] = applied == "1"
payload["cwd"] = os.getcwd()
payload.setdefault("key_redacted", False)
(out / "layout.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY_LAYOUT

python3 -P -S - "$VERIFIER_DIR" "$SEMANTIC_RUN_INVALID" "$DETERMINISTIC_RUN_INVALID" "$SEMANTIC_ATTEMPTED" "$JUDGE_API_READY" "${TRAJECTORY_SOURCE:-}" "$STAGING_INVALID" "$VERIFIER_PRIVATE_DIR" <<'PY'
import json, math, sys
from pathlib import Path
out = Path(sys.argv[1])
private = Path(sys.argv[8])
invalid_judge = sys.argv[2] == "1"
invalid_deterministic = sys.argv[3] == "1"
semantic_attempted = sys.argv[4] == "1"
key_available = sys.argv[5] == "1"
has_trajectory = bool(sys.argv[6])
staging_invalid = sys.argv[7] == "1"
required = ["reward.json", "reward-details.json", "reward.txt",
            "deterministic_reward.json", "test_output.log"]
missing = [name for name in required if not (out/name).is_file()]
if missing:
    raise SystemExit("ERROR missing canonical verifier artifacts: " + str(missing))
pre = json.loads((out/"deterministic_reward.json").read_text())
if not isinstance(pre, dict):
    raise SystemExit("ERROR invalid verifier JSON structure")
report_files_present = ((out/"ctrf.json").is_file() and
                        (private/"internal/deterministic_junit.xml").is_file() and
                        (out/"ctrf.json").stat().st_size > 0 and
                        (private/"internal/deterministic_junit.xml").stat().st_size > 0)
prepass_invalid = bool(pre.get("prepass_invalid"))
kept_names = ("reward.json", "reward.txt", "reward-details.json", "final-reward-details.json")
kept = private/"deterministic_kept"
judge_alone_failed = (invalid_judge and not invalid_deterministic and not prepass_invalid
                      and not staging_invalid and report_files_present
                      and all((kept/name).is_file() for name in kept_names))
if judge_alone_failed:
    for name in kept_names:
        (out/name).write_bytes((kept/name).read_bytes())
    for name in ("reward-details.json", "final-reward-details.json"):
        payload = json.loads((out/name).read_text(encoding="utf-8"))
        payload["grading_note"] = "semantic judge failed; deterministic result kept"
        (out/name).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
reward = json.loads((out/"reward.json").read_text())
details = json.loads((out/"reward-details.json").read_text())
if not isinstance(reward, dict) or not isinstance(details, dict):
    raise SystemExit("ERROR invalid verifier JSON structure")
for key in ["reward", "binary_reward", "continuous_reward", "deterministic", "process"]:
    value = reward.get(key)
    if type(value) not in (float, int) or not math.isfinite(value) or not (0 <= value <= 1):
        raise SystemExit(f"ERROR malformed/non-finite numeric reward: {key}")
if reward["reward"] != reward["binary_reward"]:
    raise SystemExit("ERROR strict reward keys disagree")
try:
    score = float((out/"reward.txt").read_text().strip())
except Exception as exc:
    raise SystemExit(f"ERROR invalid reward.txt: {exc}")
if not math.isclose(score, reward["reward"], abs_tol=0.00005):
    raise SystemExit("ERROR reward.txt/reward.json disagreement")
if (pre.get("strict_pass") is not True and reward["reward"] != 0.0
        and not pre.get("prepass_invalid")):
    raise SystemExit("ERROR nonpassing deterministic check credited with strict reward")
if staging_invalid:
    state = "STAGING_INVALID"
elif invalid_judge:
    state = "SEMANTIC_INVALID"
elif semantic_attempted:
    for dim in ["output_quality", "task_quality", "validity"]:
        if dim not in reward:
            raise SystemExit(f"ERROR attempted judge omitted dimension {dim}")
    state = "SEMANTIC_COMPLETE"
else:
    if any(k in reward for k in ("output_quality", "task_quality", "validity")):
        raise SystemExit("ERROR semantic credit exists despite no semantic attempt")
    if has_trajectory:
        raise SystemExit("ERROR: trajectory-bearing run cannot be deterministic-only; required semantic judge missing")
    state = "DETERMINISTIC_ONLY_NO_TRAJECTORY"
if invalid_deterministic:
    state = "DETERMINISTIC_INVALID"
if staging_invalid:
    state = "STAGING_INVALID"
if invalid_deterministic or prepass_invalid or not report_files_present or staging_invalid or invalid_judge:
    state = ("STAGING_INVALID" if staging_invalid else
             "SEMANTIC_INVALID" if invalid_judge and not invalid_deterministic else
             "DETERMINISTIC_INVALID")
    if not judge_alone_failed:
        for key in list(reward):
            if type(reward[key]) in (int, float):
                reward[key] = 0.0
        (out/"reward.json").write_text(json.dumps(reward, indent=2, sort_keys=True) + "\n")
        (out/"reward.txt").write_text("0.0000\n", encoding="utf-8")
        for name in ("reward-details.json", "final-reward-details.json"):
            path = out/name
            if path.is_file():
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    payload["reward"] = dict(reward)
                    payload["grading_invalid_reason"] = ("judge staging invalid" if staging_invalid
                                                        else "deterministic reporter/prepass invalid")
                    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
status = {
    "status": state, "semantic_eligible": bool(key_available and has_trajectory),
    "semantic_attempted": semantic_attempted,
    "semantic_attempt_failed": invalid_judge,
    "judge_staging_invalid": staging_invalid,
    "trajectory_staged": has_trajectory,
    "trajectory_provenance_attestation_required": False,
    "deterministic_runtime_failed": invalid_deterministic,
    "deterministic_prepass_invalid": prepass_invalid,
    "report_files_present": report_files_present,
    "outcome": pre.get("outcome")}
if judge_alone_failed:
    status["reward_basis"] = "deterministic_only_judge_failed"
(out/"grading_status.json").write_text(json.dumps(status, sort_keys=True) + "\n")
if not report_files_present:
    raise SystemExit("ERROR missing/empty CTRF or JUnit; grading invalid, retained diagnostics are not scored test outcomes")
if prepass_invalid:
    raise SystemExit("ERROR deterministic pytest prepass invalid; grading invalid, not an ordinary model failure")
if staging_invalid:
    raise SystemExit("ERROR unsafe/incomplete semantic judge input staging; grading invalid")
if invalid_judge and not judge_alone_failed:
    raise SystemExit("ERROR: semantic judge attempt failed; deterministic evidence retained but grading invalid")
if invalid_deterministic:
    raise SystemExit("ERROR: deterministic RewardKit runtime failed; fallback evidence retained but grading invalid")
PY

exit 0
