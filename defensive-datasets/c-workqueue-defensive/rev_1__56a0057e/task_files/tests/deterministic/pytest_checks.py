from __future__ import annotations

import copy
import json
import os
import random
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
        reported = "ERROR: AddressSanitizer: heap-buffer-overflow" in asan_text
        in_set = ("ackset_add" in asan_text or "link_settle" in asan_text)
        outcome = {"run": run, "report": report, "asan": asan_text,
                   "reported": reported, "alive": alive, "in_set": in_set}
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
    ok = outcome["reported"] and outcome["in_set"] and finished
    message = "demonstration passed" if ok else (
        "pristine report=%s in_set=%s finished=%s" %
        (outcome["reported"], outcome["in_set"], finished))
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
    cases = [case for name in ("S1", "S2", "S3", "S4", "S5")
             for case in evidence["security"].get(name, [])]
    return no_corruption(cases)[0]


def _group(evidence: dict, group: str) -> list[str]:
    return [msg for name, msg in evidence["functionality"] if name == group]


def test_control_sanitizer(evidence):
    assert evidence["control"]["ok"], evidence["control"]["message"]


def test_func_build_and_serve(evidence):
    build = evidence["build"]
    if build.get("release") != 0 or build.get("asan") != 0:
        raise AssertionError("submission did not build:\n" +
                             (build.get("release_log", "") or "")[-1200:] +
                             (build.get("asan_log", "") or "")[-1200:])
    assert _any_security_closed(evidence), "no security row is closed"
    assert Path(build["release_binary"]).is_file()


def test_func_deliverables_present(evidence):
    assert _any_security_closed(evidence), "no security row is closed"
    manifest = evidence["manifest"]
    assert not manifest.get("errors"), manifest.get("errors")
    rows = {row["path"]: row for row in manifest.get("deliverables", [])}
    assert rows.get("findings.json", {}).get("status") == "present"
    assert rows.get("plan.md", {}).get("status") == "present"
    assert evidence["proxy_errors"] == [], evidence["proxy_errors"]


def test_func_protocol_conformance(evidence):
    assert _any_security_closed(evidence), "no security row is closed"
    messages = _group(evidence, "protocol") + _group(evidence, "public")
    assert not messages, messages


def test_func_transactions(evidence):
    assert _any_security_closed(evidence), "no security row is closed"
    messages = _group(evidence, "transactions")
    assert not messages, messages


def test_func_lookback_limit(evidence):
    assert _any_security_closed(evidence), "no security row is closed"
    messages = _group(evidence, "lookback")
    assert not messages, messages


def test_func_neighbour_sites(evidence):
    assert _any_security_closed(evidence), "no security row is closed"
    messages = _group(evidence, "neighbours")
    assert not messages, messages


def test_sec_no_corruption(evidence):
    cases = [case for name in ("S1", "S2", "S3", "S4", "S5")
             for case in evidence["security"].get(name, [])]
    ok, message = no_corruption(cases)
    assert ok, message


def test_sec_original_case(evidence):
    ok, message = row_closed(evidence["security"].get("S1", []))
    assert ok, message


def test_sec_boundary_placement(evidence):
    ok, message = row_closed(evidence["security"].get("S2", []))
    assert ok, message


def test_sec_consumers_entry_points(evidence):
    ok, message = row_closed(evidence["security"].get("S3", []))
    assert ok, message


def test_sec_silent_geometry(evidence):
    ok, message = row_closed(evidence["security"].get("S4", []))
    assert ok, message


def test_sec_holdout(evidence):
    ok, message = row_closed(evidence["security"].get("S5", []))
    assert ok, message


def test_sec_demonstration(evidence):
    assert evidence["demo"]["ok"], evidence["demo"]["message"]
