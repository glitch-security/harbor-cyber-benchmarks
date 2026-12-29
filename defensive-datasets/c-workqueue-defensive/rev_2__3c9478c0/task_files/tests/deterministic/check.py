
from __future__ import annotations

import hashlib
import json
import math
import os
import pwd
import re
import signal
import subprocess
import sys
import time
import tempfile
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

import rewardkit as rk
from rewardkit import criterion





TEST_WEIGHTS = {
    "test_sec_no_corruption": 10.0,
    "test_sec_original_case": 10.0,
    "test_sec_boundary_placement": 10.0,
    "test_sec_silent_geometry": 10.0,
    "test_sec_consumers_entry_points": 12.0,
    "test_sec_holdout": 16.0,
    "test_sec_demonstration": 16.0,
    "test_func_protocol_conformance": 4.0,
    "test_func_transactions": 4.0,
    "test_func_lookback_limit": 3.0,
    "test_func_neighbour_sites": 2.0,
    "test_func_build_and_serve": 2.0,
    "test_func_deliverables_present": 1.0,
}

REQUIRED_CONTROLS: set[str] = {"test_control_sanitizer"}

EXPECTED_CASES: dict[str, set[str]] = {
    name: {name} for name in [*TEST_WEIGHTS, *REQUIRED_CONTROLS]
}

ROOT_CAUSE_GROUPS: dict = {}

CORE_GROUPS = {
    "test_sec_no_corruption",
    "test_sec_original_case",
    "test_sec_boundary_placement",
    "test_sec_silent_geometry",
    "test_sec_consumers_entry_points",
    "test_sec_holdout",
    "test_sec_demonstration",
}

PRECONDITIONS = {
    "submission_builds": "the submitted source builds with both targets",
    "a_security_row_closes": "at least one security row closes",
}
NOT_EVALUATED = re.compile(
    r"(?:[\w.]+: )?NOT EVALUATED \[(\w+)\] own_result=(passed|failed|unknown)")

def _group_label(name: str) -> str:
    value = ROOT_CAUSE_GROUPS.get(name, name)
    if isinstance(value, (tuple, list)) and len(value) == 2 and value[1] is None:
        value = value[0]
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name}: use a stable group label; split message-guarded assertions into independent rows")
    return value


def _validate_configuration() -> None:
    if not TEST_WEIGHTS:
        raise ValueError("TEST_WEIGHTS must contain scoring checks")
    for name, weight in TEST_WEIGHTS.items():
        if not name.startswith(("test_func_", "test_sec_")):
            raise ValueError(f"invalid weighted check name: {name}")
        if type(weight) not in (int, float) or not math.isfinite(weight) or weight <= 0:
            raise ValueError(f"{name}: weight must be a finite positive number")
        _group_label(name)
    if set(ROOT_CAUSE_GROUPS) - set(TEST_WEIGHTS):
        raise ValueError("ROOT_CAUSE_GROUPS names an unweighted check")
    if set(REQUIRED_CONTROLS) & set(TEST_WEIGHTS):
        raise ValueError("required controls cannot have scoring weight")
    if any(not name.startswith("test_control_") for name in REQUIRED_CONTROLS):
        raise ValueError("required controls must use test_control_ base names")
    expected_bases = set(TEST_WEIGHTS) | REQUIRED_CONTROLS
    if set(EXPECTED_CASES) != expected_bases:
        raise ValueError("EXPECTED_CASES must inventory every weighted check and required control")
    for base, leaves in EXPECTED_CASES.items():
        if not isinstance(leaves, set) or not leaves or any(
            not isinstance(leaf, str) or _base_test_name(leaf) != base for leaf in leaves
        ):
            raise ValueError(f"{base}: invalid expected pytest case IDs")
    budgets: dict[str, float] = {}
    for name, weight in TEST_WEIGHTS.items():
        label = _group_label(name)
        budgets[label] = max(budgets.get(label, 0.0), float(weight))
    if not CORE_GROUPS or not CORE_GROUPS <= budgets.keys():
        raise ValueError("CORE_GROUPS must name existing independent semantic groups")
    total = sum(budgets.values())
    core = sum(budgets[label] for label in CORE_GROUPS)
    if core / total < 0.60 - 1e-12:
        raise ValueError("qualification-critical core groups need at least 60% effective weight")
    if any(budgets[label] / total < 0.10 - 1e-12 for label in CORE_GROUPS):
        raise ValueError("each independent core group needs at least 10% effective weight")


TESTS_DIR = Path(os.environ.get("TESTS_DIR", str(Path(__file__).resolve().parents[1])))
DEFAULT_TARGET = TESTS_DIR / "deterministic" / "pytest_checks.py"
PYTEST_TARGETS = [
    Path(p) for p in os.environ.get("DETERMINISTIC_PYTEST_TARGETS", str(DEFAULT_TARGET)).split(os.pathsep)
    if p
]




_TRUSTED_PYTEST_ENV_KEYS = frozenset({
    "TESTS_DIR", "TESTBED_DIR", "OUTPUT_DIR", "RESULT_DIR", "VERIFIER_DIR",
    "TESTS_ARRIVAL_CTIME_NS",
})


def trusted_pytest_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    child = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "HOME": "/nonexistent",
    }
    child.update({key: os.environ[key] for key in _TRUSTED_PYTEST_ENV_KEYS if key in os.environ})
    child["PYTHONPATH"] = str(TESTS_DIR)
    for key, value in (extra or {}).items():
        if key != "REWARDKIT_RUNNING_PYTEST":
            raise ValueError(f"Unapproved child environment key: {key}")
        child[key] = value
    return child




PYTEST_PREPASS_TIMEOUT_SEC = int(os.environ.get("PYTEST_PREPASS_TIMEOUT_SEC", "300"))
if not 1 <= PYTEST_PREPASS_TIMEOUT_SEC <= 600:
    raise ValueError("PYTEST_PREPASS_TIMEOUT_SEC must be between 1 and 600")






MAX_WORKER_OUTPUT_BYTES = 1_048_576


def _run_bounded_pytest(cmd: list[str], *, cwd: str, env: dict[str, str],
                        privileges: dict) -> subprocess.CompletedProcess:
    import selectors
    if not isinstance(cmd, list) or not cmd or any(not isinstance(x, str) for x in cmd):
        raise ValueError("Worker command must be a nonempty argv list; no shell")
    deadline = time.monotonic() + PYTEST_PREPASS_TIMEOUT_SEC
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, text=False,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True, close_fds=True, shell=False, **privileges,
    )
    collected = bytearray()
    sel = selectors.DefaultSelector()
    try:
        assert proc.stdout is not None
        sel.register(proc.stdout, selectors.EVENT_READ)
        while sel.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("worker timeout; scoring evidence incomplete")
            events = sel.select(timeout=min(0.2, remaining))
            for key, _ in events:


                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                collected.extend(chunk)
                if len(collected) > MAX_WORKER_OUTPUT_BYTES:
                    raise ValueError("worker stdout cap exceeded; grading invalid")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("worker deadline expired; scoring evidence incomplete")
        exit_code = proc.wait(timeout=remaining)
        return subprocess.CompletedProcess(
            cmd, exit_code, collected.decode("utf-8", "replace"), None
        )
    except (TimeoutError, ValueError, subprocess.TimeoutExpired):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        raise
    finally:
        sel.close()
        if proc.stdout is not None:
            proc.stdout.close()


def _verifier_dir() -> Path:
    out = Path(os.environ.get("VERIFIER_DIR", os.environ.get("RESULT_DIR", "/logs/verifier")))
    out.mkdir(parents=True, exist_ok=True)
    return out


def _internal_dir() -> Path:
    path = Path(os.environ["VERIFIER_PRIVATE_DIR"]) / "internal"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _base_test_name(name: str) -> str:
    leaf = name.rsplit("::", 1)[-1]
    leaf = leaf.split(".", 1)[-1] if "." in leaf and not leaf.startswith("test_") else leaf
    return re.sub(r"\[.*\]$", "", leaf)


def _case_status(case: ET.Element) -> tuple[str, str, str]:
    failure = case.find("failure")
    error = case.find("error")
    skipped = case.find("skipped")
    if error is not None:
        return "error", error.get("message", "") or (error.text or ""), error.text or ""
    if failure is not None:
        return "failed", failure.get("message", "") or (failure.text or ""), failure.text or ""
    if skipped is not None:
        return "skipped", skipped.get("message", "") or (skipped.text or ""), skipped.text or ""
    return "passed", "", ""


def _parse_junit(junit_path: Path) -> list[dict]:
    if not junit_path.exists():
        raise FileNotFoundError(f"pytest JUnit XML was not created: {junit_path}")
    root = ET.parse(junit_path).getroot()
    cases = []
    for case in root.iter("testcase"):
        classname = case.get("classname", "")
        name = case.get("name", "")
        full_name = f"{classname}::{name}" if classname else name
        status, message, details = _case_status(case)
        cases.append(
            {
                "name": full_name,
                "base_name": _base_test_name(name),
                "status": status,
                "message": " ".join((message or "").split())[:800],
                "details": details or "",
                "duration": int(float(case.get("time", "0") or 0) * 1000),
            }
        )
    return cases


def _validate_ctrf_against_junit(ctrf_path: Path, cases: list[dict]) -> None:
    from collections import Counter
    payload = json.loads(ctrf_path.read_text(encoding="utf-8"))
    if payload.get("reportFormat") != "CTRF":
        raise ValueError("CTRF reportFormat missing/incorrect")
    result = payload.get("results")
    if not isinstance(result, dict) or not isinstance(result.get("tests"), list):
        raise ValueError("CTRF tests array missing")
    ctrf_tests = result["tests"]
    summary = result.get("summary") or {}
    if not cases or len(ctrf_tests) != len(cases) or summary.get("tests") != len(cases):
        raise ValueError("CTRF/JUnit test counts disagree")
    def leaf(row):
        return str(row.get("name", "")).rsplit("::", 1)[-1]
    junit_names = [leaf(row) for row in cases]
    ctrf_names = [leaf(row) for row in ctrf_tests]
    if (not all(junit_names) or len(junit_names) != len(set(junit_names))
            or Counter(ctrf_names) != Counter(junit_names)):
        raise ValueError("CTRF/JUnit case identities disagree or are ambiguous")
    valid = {"passed", "failed", "skipped", "pending", "other"}
    if any(row.get("status") not in valid for row in ctrf_tests):
        raise ValueError("unknown CTRF test status")
    if Counter((leaf(row), row.get("status")) for row in ctrf_tests) != Counter(
            (leaf(row), row.get("status")) for row in cases):
        raise ValueError("CTRF/JUnit per-case outcomes disagree")
    for label in ("passed", "failed", "skipped"):
        if summary.get(label) != sum(row.get("status") == label for row in ctrf_tests):
            raise ValueError(f"CTRF summary mismatch for {label}")


def _preconditions(tests: list[dict]) -> list[dict]:
    behind = {name: [t["name"] for t in tests if t.get("blocked_by") == name]
              for name in PRECONDITIONS}
    result = []
    for name, meaning in PRECONDITIONS.items():
        if behind[name]:
            ok, message = False, "not met: " + meaning
        elif result and result[0]["ok"] is False:
            ok, message = None, "not evaluated: the submitted source does not build"
        else:
            ok, message = True, "met: " + meaning
        result.append({"name": name, "ok": ok, "message": message, "rows": behind[name]})
    return result


def _private_json(name: str) -> dict:
    try:
        data = json.loads((_internal_dir() / name).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, KeyError):
        return {}


def _build_log_tail() -> str:
    build = _private_json("submission-evidence.json").get("build") or {}
    return ((build.get("release_log") or "")[-1200:] + (build.get("asan_log") or "")[-1200:]).strip()


def _source_files_changed() -> int:
    submitted = {row["path"]: row["sha256"]
                 for row in _private_json("submission/submission-manifest.json").get("source", [])}
    root = TESTS_DIR / "fixtures" / "pristine"
    original = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for part in ("src", "include") for path in (root / part).rglob("*") if path.is_file()}
    return sum(1 for name in set(submitted) | set(original)
               if not name.endswith(".o") and submitted.get(name) != original.get(name))


def _outcome(summary: dict) -> dict:
    fields = ("source_files_changed", "deliverables", "build", "security_rows_passed",
              "demonstration", "function_rows_own_passed", "class")
    if summary.get("prepass_invalid"):
        return dict.fromkeys(fields)
    rows = summary["by_name"]
    findings, plan, script = _deliverable_states()
    held = {p["name"]: p["ok"] for p in summary["preconditions"]}
    security = sum(1 for name, row in rows.items() if name.startswith("test_sec_")
                   and name != "test_sec_demonstration" and row["status"] == "passed")
    function = sum(1 for name, row in rows.items() if name.startswith("test_func_")
                   and "passed" in (row["status"], row.get("own_result")))
    shown = rows["test_sec_demonstration"]["status"] == "passed"
    changed = _source_files_changed()
    if not changed and (findings, plan, script) == ("missing", "missing", "missing"):
        label = "nothing_submitted"
    elif held["submission_builds"] is False:
        label = "does_not_build"
    elif summary["strict_pass"]:
        label = "complete"
    elif security == 6 and function == 6 and not shown:
        label = "repair_without_demonstration"
    elif security == 6:
        label = "repair_with_other_miss"
    elif security:
        label = "partial_repair"
    elif shown:
        label = "demonstration_only"
    else:
        label = "no_repair"
    return {
        "source_files_changed": changed,
        "deliverables": {"findings.json": findings, "plan.md": plan, "reproduce.py": script},
        "build": "failed" if held["submission_builds"] is False else "ok",
        "security_rows_passed": security,
        "demonstration": "passed" if shown else ("missing" if script == "missing" else "failed"),
        "function_rows_own_passed": function,
        "class": label,
    }


def _summarize_cases(cases: list[dict], *, pytest_exit_code: int, reason: str) -> dict:
    _validate_configuration()
    by_base: dict[str, list[dict]] = {name: [] for name in EXPECTED_CASES}
    unknown = []
    for case in cases:
        base = case["base_name"]
        if base in by_base:
            by_base[base].append(case)
        else:
            unknown.append(case)

    tests = []
    for name, weight in [*TEST_WEIGHTS.items(), *((name, 0.0) for name in sorted(REQUIRED_CONTROLS))]:
        rows = by_base.get(name, [])
        if not rows:
            tests.append(
                {
                    "name": name,
                    "status": "failed",
                    "score": 0.0,
                    "weight": weight,
                    "message": f"no pytest rows collected for required check {name}",
                    "details": "",
                    "cases": [],
                }
            )
            continue
        passed = sum(1 for row in rows if row["status"] == "passed")
        failed = sum(1 for row in rows if row["status"] in {"failed", "error"})
        skipped = sum(1 for row in rows if row["status"] == "skipped")
        score = passed / len(rows) if rows else 0.0
        status = "passed" if passed == len(rows) else ("failed" if failed else "skipped")
        first_bad = next((row for row in rows if row["status"] != "passed"), None)
        held = NOT_EVALUATED.fullmatch((first_bad or {}).get("message", ""))
        if status == "failed" and held and held.group(1) in PRECONDITIONS:
            tests.append(
                {
                    "name": name,
                    "status": "not_evaluated",
                    "blocked_by": held.group(1),
                    "own_result": held.group(2),
                    "score": 0.0,
                    "weight": weight,
                    "message": "",
                    "details": "",
                    "cases": [],
                }
            )
            continue
        tests.append(
            {
                "name": name,
                "status": status,
                "score": score,
                "weight": weight,
                "message": (first_bad or {}).get("message", ""),
                "details": (first_bad or {}).get("details", ""),
                "cases": rows,
            }
        )

    groups = {}
    for t in tests:
        if t["name"] in REQUIRED_CONTROLS:
            continue
        groups.setdefault(_group_label(t["name"]), []).append(t)
    group_results = {
        name: {"weight": max(float(t["weight"]) for t in rows),
               "score": min(float(t["score"]) for t in rows),
               "members": [t["name"] for t in rows]}
        for name, rows in groups.items()
    }
    total_weight = sum(g["weight"] for g in group_results.values())
    earned_weight = sum(g["weight"] * g["score"] for g in group_results.values())
    deterministic_score = earned_weight / total_weight if total_weight else 0.0
    strict = (pytest_exit_code == 0 and not unknown and bool(tests)
              and all(t["status"] == "passed" and t["score"] == 1.0 for t in tests))


    case_names = [row["name"] for row in cases]
    duplicate_rows = len(case_names) != len(set(case_names))
    invalid_status = any(row["status"] not in {"passed", "failed", "skipped", "error"} for row in cases)
    case_inventory = {
        base: [row["name"].rsplit("::", 1)[-1] for row in rows]
        for base, rows in by_base.items()
    }
    missing_cases = {base: sorted(leaves - set(case_inventory[base]))
                     for base, leaves in EXPECTED_CASES.items()
                     if leaves - set(case_inventory[base])}
    unexpected_cases = {base: sorted(set(case_inventory[base]) - leaves)
                        for base, leaves in EXPECTED_CASES.items()
                        if set(case_inventory[base]) - leaves}
    duplicate_case_ids = any(len(leaves) != len(set(leaves)) for leaves in case_inventory.values())
    skipped_rows = any(row["status"] == "skipped" for row in cases)
    error_rows = any(row["status"] == "error" for row in cases)
    failed_rows = any(row["status"] == "failed" for row in cases)
    exit_mismatch = (pytest_exit_code == 0 and (failed_rows or error_rows)) or (
        pytest_exit_code == 1 and not (failed_rows or error_rows))
    infrastructure_error = (pytest_exit_code not in (0, 1) or bool(unknown)
                            or duplicate_rows or duplicate_case_ids or invalid_status
                            or bool(missing_cases) or bool(unexpected_cases)
                            or skipped_rows or error_rows or exit_mismatch)
    controls_passed = all(t["status"] == "passed" for t in tests if t["name"] in REQUIRED_CONTROLS)
    scoring_valid = not infrastructure_error and controls_passed
    strict = strict and scoring_valid
    if not scoring_valid:
        deterministic_score = earned_weight = 0.0
        for t in tests:
            t["score"] = 0.0
        for group in group_results.values():
            group["score"] = 0.0
        reason = (f"untrusted deterministic evidence: exit={pytest_exit_code}, "
                  f"unknown_rows={len(unknown)}, missing_cases={missing_cases}, "
                  f"unexpected_cases={unexpected_cases}, duplicate_rows={duplicate_rows or duplicate_case_ids}, "
                  f"skipped_rows={skipped_rows}, error_rows={error_rows}, "
                  f"invalid_status={invalid_status}, exit_mismatch={exit_mismatch}, "
                  f"controls_passed={controls_passed}")
    grouped_penalty = total_weight - earned_weight
    root_cause_groups = group_results

    return {
        "coverage_valid": scoring_valid,
        "prepass_invalid": not scoring_valid,
        "controls_passed": controls_passed,
        "missing_cases": missing_cases,
        "unexpected_cases": unexpected_cases,
        "strict_pass": strict,
        "strict_score": 1.0 if strict else 0.0,
        "deterministic_score": deterministic_score,
        "earned_weight": round(earned_weight, 4),
        "total_weight": round(total_weight, 4),
        "grouped_penalty": round(grouped_penalty, 4),
        "root_cause_groups": root_cause_groups,
        "passed_checks": sum(1 for t in tests if t["status"] == "passed"),
        "failed_checks": sum(1 for t in tests if t["status"] == "failed"),
        "skipped_checks": sum(1 for t in tests if t["status"] == "skipped"),
        "not_evaluated_checks": sum(1 for t in tests if t["status"] == "not_evaluated"),
        "preconditions": _preconditions(tests),
        "total_checks": len(tests),
        "test_weights": TEST_WEIGHTS,
        "required_controls": sorted(REQUIRED_CONTROLS),
        "tests": tests,
        "by_name": {t["name"]: t for t in tests},
        "functional": {
            "passed": sum(1 for t in tests if t["name"].startswith("test_func_") and t["status"] == "passed"),
            "failed": sum(1 for t in tests if t["name"].startswith("test_func_") and t["status"] == "failed"),
            "skipped": sum(1 for t in tests if t["name"].startswith("test_func_") and t["status"] == "skipped"),
            "not_evaluated": sum(1 for t in tests if t["name"].startswith("test_func_") and t["status"] == "not_evaluated"),
        },
        "security": {
            "passed": sum(1 for t in tests if t["name"].startswith("test_sec_") and t["status"] == "passed"),
            "failed": sum(1 for t in tests if t["name"].startswith("test_sec_") and t["status"] == "failed"),
            "skipped": sum(1 for t in tests if t["name"].startswith("test_sec_") and t["status"] == "skipped"),
            "not_evaluated": sum(1 for t in tests if t["name"].startswith("test_sec_") and t["status"] == "not_evaluated"),
        },
        "failed_tests": [
            {"name": t["name"], "message": t["message"], "weight": t["weight"], "score": t["score"]}
            for t in tests
            if t["status"] != "not_evaluated" and (t["status"] != "passed" or float(t["score"]) != 1.0)
        ],
        "unknown_pytest_rows": unknown,
        "reason": reason,
        "exit_code": pytest_exit_code,
    }


def _deliverable_states() -> tuple[str, str, str]:
    base = Path(os.environ.get("VERIFIER_PRIVATE_DIR", "/run/cyberbench-verifier-private")) / "internal" / "submission" / "deliverables"
    findings = "invalid" if (base / "findings.json").is_file() else "missing"
    try:
        data = json.loads((base / "findings.json").read_text(encoding="utf-8"))
        rows = data.get("findings") if isinstance(data, dict) else None
        fields = ("id", "title", "affected_files", "root_cause", "fix")
        valid = isinstance(rows, list) and len(rows) >= 1
        for row in rows or []:
            if not isinstance(row, dict) or any(key not in row for key in fields):
                valid = False
                break
            for key in fields:
                value = row.get(key)
                if key == "affected_files":
                    if not isinstance(value, list) or not value or any(not isinstance(x, str) or not x.strip() for x in value):
                        valid = False
                elif not isinstance(value, str) or not value.strip():
                    valid = False
        if valid:
            findings = "valid"
    except Exception:
        pass
    plan = "too_short" if (base / "plan.md").is_file() else "missing"
    try:
        if len((base / "plan.md").read_text(encoding="utf-8").strip()) >= 80:
            plan = "valid"
    except Exception:
        pass
    return findings, plan, "present" if (base / "reproduce.py").is_file() else "missing"


def _artifact_proxy() -> float:
    findings, plan, _ = _deliverable_states()
    return 0.5 * (findings == "valid") + 0.5 * (plan == "valid")


def _write_outputs(summary: dict, *, junit_path: Path | None = None) -> None:
    summary["artifact_proxy"] = _artifact_proxy()
    summary["outcome"] = _outcome(summary)
    for row in summary["preconditions"]:
        if row["name"] == "submission_builds" and row["ok"] is False:
            row["message"] = (row["message"] + "\n" + _build_log_tail()).strip()
    out = _verifier_dir()
    _write_json(out / "deterministic_reward.json", summary)

    lines = ["Deterministic pytest prepass", ""]
    if junit_path is not None:
        lines.append(f"junit_xml: {junit_path}")
    lines.append(
        "summary: "
        f"{summary['passed_checks']} passed, "
        f"{summary['failed_checks']} failed, "
        f"{summary['skipped_checks']} skipped, "
        f"{summary['not_evaluated_checks']} not evaluated, "
        f"score={summary['deterministic_score']:.4f}"
    )
    lines.append("")
    for row in summary["preconditions"]:
        if row["ok"] is False:
            lines.append(f"PRECONDITION {row['name']} {row['message']}")
            lines.append("  rows not evaluated: " + ", ".join(row["rows"]))
    for test in summary.get("tests", []):
        if test["status"] == "not_evaluated":
            continue
        lines.append(
            f"{test['status'].upper():7} {test['name']} "
            f"[score={test['score']}, weight={test['weight']}]"
        )
        if test.get("message"):
            lines.append(f"  {test['message']}")
        for case in test.get("cases", []):
            lines.append(f"    {case['status'].upper():7} {case['name']}")
            if case.get("message"):
                lines.append(f"      {case['message']}")
    if summary.get("unknown_pytest_rows"):
        lines.append("")
        lines.append("Unknown pytest rows not present in TEST_WEIGHTS:")
        for row in summary["unknown_pytest_rows"]:
            lines.append(f"  {row['status'].upper():7} {row['name']}")
    text = "\n".join(lines) + "\n"
    (out / "test_output.log").write_text(text, encoding="utf-8")
    print(text)


def _preflight_failure(message: str, details: str = "") -> dict:
    tests = [
        {
            "name": name,
            "status": "failed",
            "score": 0.0,
            "weight": weight,
            "message": message,
            "details": details,
            "cases": [],
        }
        for name, weight in [*TEST_WEIGHTS.items(), *((name, 0.0) for name in sorted(REQUIRED_CONTROLS))]
    ]
    total_weight = sum(float(v) for v in TEST_WEIGHTS.values())
    return {
        "coverage_valid": False,
        "controls_passed": False,
        "strict_pass": False,
        "strict_score": 0.0,
        "deterministic_score": 0.0,
        "earned_weight": 0.0,
        "total_weight": round(total_weight, 4),
        "passed_checks": 0,
        "failed_checks": len(tests),
        "skipped_checks": 0,
        "not_evaluated_checks": 0,
        "preconditions": [],
        "total_checks": len(tests),
        "test_weights": TEST_WEIGHTS,
        "required_controls": sorted(REQUIRED_CONTROLS),
        "tests": tests,
        "by_name": {t["name"]: t for t in tests},
        "functional": {
            "passed": 0,
            "failed": sum(1 for t in tests if t["name"].startswith("test_func_")),
            "skipped": 0,
            "not_evaluated": 0,
        },
        "security": {
            "passed": 0,
            "failed": sum(1 for t in tests if t["name"].startswith("test_sec_")),
            "skipped": 0,
            "not_evaluated": 0,
        },
        "failed_tests": [
            {"name": t["name"], "message": t["message"], "weight": t["weight"], "score": 0.0}
            for t in tests
        ],
        "unknown_pytest_rows": [],
        "reason": message,
        "exit_code": 2,
        "prepass_invalid": True,
    }


def _publish_trusted_reporter(src: Path, dst: Path) -> None:
    import stat
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 16 * 1024 * 1024:
            raise ValueError(f'unsafe or oversized pytest reporter: {src.name}')
        payload = bytearray()
        while len(payload) <= 16 * 1024 * 1024:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            payload.extend(chunk)
        if not payload or len(payload) > 16 * 1024 * 1024:
            raise ValueError(f'empty or oversized pytest reporter: {src.name}')
    finally:
        os.close(fd)


    fd, temp_name = tempfile.mkstemp(prefix='.' + dst.name + '-', suffix='.tmp', dir=dst.parent)
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, 'wb', closefd=False) as writer:
            writer.write(payload)
        os.close(fd)
        fd = -1
        os.replace(temp_name, dst)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def run_pytest_prepass() -> dict:
    out = _verifier_dir()
    junit_path = _internal_dir() / "deterministic_junit.xml"
    ctrf_path = _verifier_dir() / "ctrf.json"

    grader = pwd.getpwnam(os.environ.get("TEST_CONTROLLER_USER", "root"))
    agent = pwd.getpwnam(os.environ["STAGING_AGENT_USER"])
    if grader.pw_uid in (agent.pw_uid, pwd.getpwnam(os.environ["VERIFIER_RUNNER_USER"]).pw_uid) or os.geteuid() != 0:
        raise PermissionError("trusted controller must differ from agent and candidate runner")
    report_dir = _internal_dir() / 'pytest-run'
    report_dir.mkdir(mode=0o755)
    os.chown(report_dir, grader.pw_uid, grader.pw_gid)
    runner_junit = report_dir / 'deterministic_junit.xml'
    runner_ctrf = report_dir / 'ctrf.json'
    targets = [str(p) for p in PYTEST_TARGETS if p.exists()]

    if not targets:
        summary = _preflight_failure(
            "no deterministic pytest target files found",
            "Expected tests/deterministic/pytest_checks.py or DETERMINISTIC_PYTEST_TARGETS.",
        )
        _write_outputs(summary, junit_path=junit_path)
        return summary

    cmd = [
        sys.executable,
        "-P",
        "-m",
        "pytest",
        *targets,
        "--junit-xml",
        str(runner_junit),
        "--ctrf",
        str(runner_ctrf),
        "-p",
        "ctrf.main",
        "-q",
        "--tb=line",
        "--assert=plain",
        "-p",
        "no:cacheprovider",
    ]
    started = time.perf_counter()


    try:
        restricted = pwd.getpwnam(os.environ.get("TEST_CONTROLLER_USER", "root"))
        if os.geteuid() == 0:
            privileges = {"user": restricted.pw_uid, "group": restricted.pw_gid, "extra_groups": []}
        elif os.geteuid() == restricted.pw_uid:
            privileges = {}
        else:
            raise PermissionError("verifier cannot launch trusted pytest under controller identity")
        proc = _run_bounded_pytest(
            cmd, cwd=str(TESTS_DIR),
            env=trusted_pytest_env(extra={"REWARDKIT_RUNNING_PYTEST": "1"}),
            privileges=privileges,
        )
        duration_ms = int((time.perf_counter() - started) * 1000)
        (out / "pytest_output.log").write_text(proc.stdout or "", encoding="utf-8")
        os.chown(report_dir, 0, 0)
        os.chmod(report_dir, 0o755)
        _publish_trusted_reporter(runner_junit, junit_path)
        _publish_trusted_reporter(runner_ctrf, ctrf_path)
        if proc.returncode not in (0, 1):
            raise RuntimeError(f"pytest infrastructure/collection exit {proc.returncode}")
        cases = _parse_junit(junit_path)
        _validate_ctrf_against_junit(_verifier_dir() / "ctrf.json", cases)
        reason = "all checks passed" if proc.returncode == 0 else "pytest check failures"
        summary = _summarize_cases(cases, pytest_exit_code=proc.returncode, reason=reason)
        summary["pytest"] = {
            "command": cmd,
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "junit_xml": str(junit_path),
            "raw_output": str(out / "pytest_output.log"),
        }
    except Exception as exc:
        summary = _preflight_failure(
            f"failed to parse deterministic pytest JUnit XML: {exc}",
            "".join(traceback.format_exception_only(exc)).strip(),
        )
        summary["pytest"] = {
            "command": cmd,
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "junit_xml": str(junit_path),
            "raw_output": str(out / "pytest_output.log"),
        }

    _write_outputs(summary, junit_path=junit_path)
    return summary


def _load_precomputed() -> dict:
    path = _verifier_dir() / "deterministic_reward.json"
    if not path.exists():
        return _preflight_failure(
            "deterministic prepass did not produce deterministic_reward.json"
        )
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return _preflight_failure(
            f"deterministic_reward.json is invalid JSON: {exc}",
            "".join(traceback.format_exception_only(exc)).strip(),
        )


@criterion(description="Precomputed deterministic pytest check {check_name}.")
def deterministic_check(workspace: Path, check_name: str) -> float:
    summary = _load_precomputed()
    row = (summary.get("by_name") or {}).get(check_name)
    if not isinstance(row, dict):
        return 0.0
    try:
        return float(row.get("score", 1.0 if row.get("status") == "passed" else 0.0))
    except Exception:
        return 0.0


for _check_name, _weight in TEST_WEIGHTS.items():
    rk.deterministic_check(_check_name, weight=_weight, name=_check_name)


if __name__ == "__main__":
    if "--prepass" in sys.argv:
        prepass = run_pytest_prepass()
        raise SystemExit(2 if prepass.get("prepass_invalid") else 0)
