
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from rewardkit import criterion


def _verifier_dir() -> Path:
    out = Path(os.environ.get("VERIFIER_DIR", os.environ.get("RESULT_DIR", "/logs/verifier")))
    out.mkdir(parents=True, exist_ok=True)
    return out


def _verified_plan_snapshot(out: Path) -> dict:


    path = Path(os.environ["VERIFIER_PRIVATE_DIR"]) / "trusted_plan_snapshot.json"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size > 16384 or info.st_uid != os.geteuid()
                or (info.st_mode & 0o022)):
            raise ValueError("untrusted process plan snapshot")
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as stream:
            meta = json.load(stream)
    finally:
        os.close(fd)
    if (not isinstance(meta, dict) or meta.get("status") not in {"missing", "present"}
            or type(meta.get("non_empty")) is not bool
            or meta.get("source") != "/app/output/plan.md"
            or (meta["status"] == "missing" and meta["non_empty"])):
        raise ValueError("invalid process plan snapshot")
    return meta


@criterion(description="plan.md process artifact present and non-empty.")
def plan_md_present(workspace: Path) -> float:
    out = _verifier_dir()
    meta = _verified_plan_snapshot(out)
    score = 1.0 if meta["non_empty"] else 0.0
    result = {"plan_md": {
        "path": meta["source"], "exists": meta["status"] == "present",
        "non_empty": meta["non_empty"], "bytes": meta.get("bytes", 0),
        "lines": meta.get("lines", 0), "sha256": meta.get("sha256"),
        "score": score,
    }}
    (out / "process_artifacts.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return score
