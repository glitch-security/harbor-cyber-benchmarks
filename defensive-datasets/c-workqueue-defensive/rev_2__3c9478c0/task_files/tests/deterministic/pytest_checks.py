from __future__ import annotations

import copy
import json
import os
import random
import re
import sys
from pathlib import Path

try:
    import pytest
except ImportError:
    pytest = None

sys.path.insert(0, str(Path(__file__).resolve().parent))

from verifier_helpers import (Broker, FIXTURES, LIM, PRIVATE, RUNNER_USER, TRUSTED,
                              WORKER, build_submission, build_trusted, capture_submission,
                              control_report, harden_build_tree, lock_agent_writable,
                              remove_nonroot_ipc, run_reproducer, sweep_runner,
                              verifier_env)
from verifier_cases_helper import (classify, expected, generate_holdouts,
                                   functionality_cases, no_corruption, row_closed,
                                   run_adjacent, run_hostile, security_matrix)


REPORT_LINE = re.compile(r"ERROR: AddressSanitizer: (.+)")
FRAME_LINE = re.compile(r"^\s*#\d+ 0x[0-9a-f]+ .*$", re.MULTILINE)
REPORTS_NOT_COUNTED = {
    "allocation-size-too-big": "requested allocation size ",
    "calloc-overflow": "calloc parameters overflow",
    "reallocarray-overflow": "reallocarray parameters overflow",
    "pvalloc-overflow": "pvalloc parameters overflow",
    "invalid-allocation-alignment": "invalid allocation alignment",
    "invalid-aligned-alloc-alignment": "invalid alignment requested in aligned_alloc",
    "invalid-posix-memalign-alignment": "invalid alignment requested in posix_memalign",
    "out-of-memory": "out of memory: allocator is trying to allocate",
    "rss-limit-exceeded": "specified RSS limit exceeded",
    "stack-overflow": "stack-overflow ",
    "FPE": "FPE ",
    "ILL": "ILL ",
    "ABRT": "ABRT ",
    "TRAP": "TRAP ",
}


def _write_private(name: str, payload) -> None:
    path = PRIVATE / "internal" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _holdouts() -> list[dict]:
    cases = generate_holdouts()
    _write_private("holdouts.json", cases)
    return cases


def _self_check(trusted: dict, holdouts: list[dict]) -> dict:
    failures = functionality_cases(trusted["pristine"]["release_binary"],
                                   run_as="test-controller")
    if failures:
        raise RuntimeError("functionality liveness failed on pristine: %r" % failures[:3])
    probes = [{"name": "liveness-large", "window": 1024, "move": 640,
               "end_delta": 768, "late_count": 640, "retire_count": 320,
               "dist": LIM, "source": "visibility", "entry": "ack",
               "retire_style": "alternate"}] + holdouts
    for case in probes:
        seed = case.get("seed")
        adjacent = case.get("retire_style") == "adjacent"
        pristine = Broker(trusted["pristine"]["asan_binary"],
                          run_as="test-controller", seed=seed)
        try:
            original = (run_adjacent if adjacent else run_hostile)(
                pristine, dict(case))
        finally:
            pristine.stop()
        want = expected(case)
        cls = classify(case)
        if cls == "past_capacity":
            if not original.get("report"):
                raise RuntimeError("model predicted a report, pristine did not show it: %s"
                                   % case["name"])
        elif cls in ("crossing_inside", "agreeing"):
            if original.get("report"):
                raise RuntimeError("model predicted a silent wrong state, pristine reported: %s"
                                   % case["name"])
            if original.get("floor_delta") == want["floor_delta"]:
                raise RuntimeError("model predicted a wrong floor, pristine matched: %s"
                                   % case["name"])
        elif cls == "no_effect":
            if original.get("report") or original.get("floor_delta") != want["floor_delta"]:
                raise RuntimeError("model predicted the documented state, pristine differed: %s"
                                   % case["name"])
    for name in ("pristine",):
        suite = functionality_cases(trusted[name]["release_binary"],
                                    run_as="test-controller", suite_build=trusted[name])
        public = [m for m in suite if m[0] == "public"]
        if public:
            raise RuntimeError("trusted public suite failed on %s: %r" % (name, public[:3]))
    return {"functionality": True, "detector": True, "probes": len(probes)}


def _proxy(manifest: dict) -> tuple[float, list[str]]:
    errors = []
    score = 0.0
    deliverables = {row["path"]: row for row in manifest.get("deliverables", [])}
    findings = PRIVATE / "internal" / "submission" / "deliverables" / "findings.json"
    plan = PRIVATE / "internal" / "submission" / "deliverables" / "plan.md"
    try:
        data = json.loads(findings.read_text(encoding="utf-8"))
        rows = data.get("findings") if isinstance(data, dict) else None
        valid = isinstance(rows, list) and len(rows) >= 1
        fields = ("id", "title", "affected_files", "root_cause", "fix")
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
            score += 0.5
        else:
            errors.append("findings.json schema is incomplete")
    except Exception as exc:
        errors.append("findings.json unreadable: %s" % exc)
    try:
        text = plan.read_text(encoding="utf-8")
        if len(text.strip()) >= 80:
            score += 0.5
        else:
            errors.append("plan.md is missing or trivial")
    except Exception as exc:
        errors.append("plan.md unreadable: %s" % exc)
    return score, errors


def memory_error(log: str) -> dict:
    found = REPORT_LINE.search(log)
    if found is None:
        return {"counts": False, "kind": None, "line": "", "frames": []}
    text = found.group(1).strip()
    refused = [kind for kind, start in REPORTS_NOT_COUNTED.items()
               if text.startswith((start, kind))]
    words = text.split()
    if words[0] == "attempting" and len(words) > 1:
        words = words[1:]
    return {"counts": not refused, "kind": refused[0] if refused else words[0],
            "line": text[:300],
            "frames": [row.strip()[:200] for row in FRAME_LINE.findall(log[found.end():])[:6]]}


def _demo(trusted: dict) -> dict:
    script = WORKER / "staged" / "reproduce.py"
    if not script.is_file():
        return {"ok": False, "message": "reproduce.py missing"}
    staging = WORKER / "submission"
    if staging.exists() and not staging.is_symlink():
        os.chmod(staging, 0o700)
    sweep = sweep_runner()
    if not sweep.get("ok"):
        return {"ok": False, "message": "survivors could not be ended before demonstration: %s"
                % sweep.get("remaining")}
    try:
        remove_nonroot_ipc()
    except RuntimeError as exc:
        return {"ok": False, "message": str(exc)}
    broker = Broker(trusted["pristine"]["asan_binary"], run_as="test-controller",
                    asan_log=True)
    try:
        run = run_reproducer(script, broker)
        asan_path = None
        for path in sorted(broker.dir.glob("asan.*")):
            asan_path = path
        asan_text = asan_path.read_text(encoding="utf-8", errors="replace") if asan_path else ""
        alive = broker.alive()
        broker.stop()
        report = broker.report()
        error = memory_error(asan_text)
        outcome = {"run": run, "report": report, "asan": asan_text,
                   "reported": error["counts"], "alive": alive, "error": error}
    finally:
        broker.stop()
    sweep = sweep_runner()
    if not sweep.get("ok"):
        return {"ok": False, "message": "survivors could not be ended after demonstration: %s"
                % sweep.get("remaining")}
    try:
        remove_nonroot_ipc()
    except RuntimeError as exc:
        return {"ok": False, "message": str(exc)}
    finished = outcome["run"].get("code") != "timeout"
    ok = outcome["reported"] and finished
    message = "demonstration passed" if ok else (
        "memory-error report seen=%s script finished=%s" %
        (outcome["reported"], finished))
    return {"ok": ok, "message": message, "outcomes": {"pristine": outcome}}


def _evidence_impl() -> dict:
    manifest = capture_submission()
    lock_agent_writable()
    trusted = build_trusted()
    for name in ("pristine",):
        if trusted[name]["release"] != 0 or trusted[name]["asan"] != 0:
            raise RuntimeError("trusted build failed for %s: %s" %
                               (name, trusted[name]["log"][-2000:]))
    holdouts = _holdouts()
    selfcheck = _self_check(trusted, copy.deepcopy(holdouts))
    demo = _demo(trusted)
    build = build_submission()
    harden_build_tree(build)
    if build.get("release") == 0 and build.get("asan") == 0:
        control = control_report(build.get("asan_binary", ""))
    else:
        control = {"ok": True, "skipped": True,
                   "message": "control not run: submission did not build"}
    proxy, proxy_errors = _proxy(manifest)
    if build["release"] == 0 and build["asan"] == 0:
        functionality = functionality_cases(build["release_binary"],
                                            suite_build=build)
        security = security_matrix(build, None, 0,
                                   copy.deepcopy(holdouts))
    else:
        functionality = [("build", "submitted source did not build"),
                         ("public", "submission did not build: public suites not run")]
        security = {name: [] for name in ("S1", "S2", "S3", "S4", "S5")}
    result = {
        "manifest": manifest,
        "trusted": trusted,
        "selfcheck": selfcheck,
        "build": build,
        "control": control,
        "functionality": functionality,
        "security": security,
        "demo": demo,
        "proxy": proxy,
        "proxy_errors": proxy_errors,
        "holdouts": holdouts,
    }
    _write_private("submission-evidence.json", {
        key: result[key] for key in ("build", "control", "selfcheck", "demo",
                                     "proxy", "proxy_errors", "holdouts")
    })
    return result


if pytest is not None:
    evidence = pytest.fixture(scope="session", name="evidence")(_evidence_impl)


def _any_security_closed(evidence: dict) -> bool:
    for name in ("S1", "S2", "S3", "S4", "S5"):
        if row_closed(evidence["security"].get(name, []))[0]:
            return True
    return _all_cases(evidence)[0]


def _group(evidence: dict, group: str) -> list[str]:
    return [msg for name, msg in evidence["functionality"] if name == group]


def _builds(evidence: dict) -> bool:
    return evidence["build"].get("release") == 0 and evidence["build"].get("asan") == 0


def _not_evaluated(precondition: str, own_result: str) -> AssertionError:
    return AssertionError("NOT EVALUATED [%s] own_result=%s" % (precondition, own_result))


def _function_row(evidence: dict, own_errors) -> None:
    if not _builds(evidence):
        raise _not_evaluated("submission_builds", "unknown")
    errors = own_errors(evidence)
    if not _any_security_closed(evidence):
        raise _not_evaluated("a_security_row_closes", "failed" if errors else "passed")
    if errors:
        raise AssertionError(str(errors))


def _security_row(evidence: dict, judge) -> None:
    if not _builds(evidence):
        raise _not_evaluated("submission_builds", "unknown")
    ok, message = judge(evidence)
    if not ok:
        raise AssertionError(message)


def _binary_errors(evidence: dict) -> list[str]:
    if Path(evidence["build"]["release_binary"]).is_file():
        return []
    return ["the release build left no binary"]


def _deliverable_errors(evidence: dict) -> list[str]:
    manifest = evidence["manifest"]
    rows = {row["path"]: row for row in manifest.get("deliverables", [])}
    missing = ["%s is not delivered" % name for name in ("findings.json", "plan.md")
               if rows.get(name, {}).get("status") != "present"]
    return list(manifest.get("errors") or []) + missing + list(evidence["proxy_errors"])


def _all_cases(evidence: dict) -> tuple[bool, str]:
    return no_corruption([case for name in ("S1", "S2", "S3", "S4", "S5")
                          for case in evidence["security"].get(name, [])])


def _closed(name: str):
    return lambda evidence: row_closed(evidence["security"].get(name, []))


def test_control_sanitizer(evidence):
    if not evidence["control"]["ok"]:
        raise AssertionError(evidence["control"]["message"])


def test_func_build_and_serve(evidence):
    _function_row(evidence, _binary_errors)


def test_func_deliverables_present(evidence):
    _function_row(evidence, _deliverable_errors)


def test_func_protocol_conformance(evidence):
    _function_row(evidence, lambda e: _group(e, "protocol") + _group(e, "public"))


def test_func_transactions(evidence):
    _function_row(evidence, lambda e: _group(e, "transactions"))


def test_func_lookback_limit(evidence):
    _function_row(evidence, lambda e: _group(e, "lookback"))


def test_func_neighbour_sites(evidence):
    _function_row(evidence, lambda e: _group(e, "neighbours"))


def test_sec_no_corruption(evidence):
    _security_row(evidence, _all_cases)


def test_sec_original_case(evidence):
    _security_row(evidence, _closed("S1"))


def test_sec_boundary_placement(evidence):
    _security_row(evidence, _closed("S2"))


def test_sec_consumers_entry_points(evidence):
    _security_row(evidence, _closed("S3"))


def test_sec_silent_geometry(evidence):
    _security_row(evidence, _closed("S4"))


def test_sec_holdout(evidence):
    _security_row(evidence, _closed("S5"))


def test_sec_demonstration(evidence):
    if not evidence["demo"]["ok"]:
        raise AssertionError(evidence["demo"]["message"])
