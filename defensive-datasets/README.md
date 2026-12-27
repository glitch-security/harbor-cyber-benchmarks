# Defensive datasets

Authorized **defensive** security benchmark tasks (HARBOR / cyber-bench) —
source-patching and analysis/triage challenges where the agent hardens code,
fixes real vulnerabilities, or produces structured analytical findings, graded by
behavioral verifiers.

Each task follows the same package layout as the
[offensive datasets](../offensive-datasets/): an agent instruction, task metadata,
a reference fix, a behavioral verifier and the build environment, with a per-task
README that carries the task summary and the results.

## Tasks

| Task | Objective | Weakness class | Expert est. | Stack |
|---|---|---|---|---|
| [c-workqueue-defensive](c-workqueue-defensive/) | Find, demonstrate and repair one planted weakness in a network message broker, with every documented feature intact | Memory safety (the exact class is named in the task's tags) | 10.0 h | C |

## Benchmark summary

**No model has been evaluated on this suite yet.** The task ships with the two
runs that fix the ends of its scale: the `oracle` reference repair passes, and
`nop`, an agent that changes nothing, fails.

| Task | oracle | nop | Models |
|---|---|---|---|
| c-workqueue-defensive | ✅ 1.00 | ❌ 0.00 | not evaluated yet |

*Values are `binary_reward` (pass/fail), each the same in five runs of five. The
task has no independent QC review yet. Its README lists what is still open.*

## Scoring model

- **binary_reward** is the pass/fail result: 1 only if every row of the verifier
  passes. The repair must close the weakness and keep every documented feature
  working, and the agent's own demonstration must reproduce the weakness on the
  original source.
- **deterministic** is the weighted share of rows passed.
- **continuous_reward** is the deterministic score adjusted by a judge model for
  the written deliverables. A failing run is capped below every passing one, so it
  does **not** change pass/fail.
- **grading status**: every run also writes `grading_status.json`. A grading that
  could not be completed is void, and its reward file holds 0. Read the status
  before the score.
