# Verifier evidence

Results of the runs that tested the verifier of the task `c-workqueue-defensive`.

The prepared submissions are our test material and are not part of the task, so they are named S01 to
S59 here and carry only their kind. No test is named.

| File | What it holds | What it shows |
| --- | --- | --- |
| `prepared-submissions-226-runs.csv` | One line for each of the 226 runs of the 59 prepared submissions on the evidence archive: strict reward, deterministic score, status, verifier time, and how many rows failed in each group | The verdict and the score of every prepared submission by kind, the 17 near misses and how each of them fails, and that no submission ever received two different results |
| `release-archive-59-runs.csv` | One run of each prepared submission on the release archive, with the continuous score | That all 17 near misses have a continuous score of exactly 0.79, and that the release gives the same verdicts |
| `anchor-runs.csv` | The ten anchor runs on the release archive, through the runner and with no model: five of the reference repair and five of an agent that changes nothing | That the reference scores 1.0 and doing nothing scores 0.0, five times each |
| `runs-with-a-transcript.csv` | Six runs with a transcript attached: with a stand-in judge, and with no judge to reach | How the three numbers behave when a judge takes part: a passing run stays at 0.80 or above, a failing run stays at 0.79 or below, and a run whose judge cannot be reached is void |
| `observer-87-runs.csv` | For each of the 87 observed runs: the number of samples, and the forbidden operations refused and allowed | The 9,515 forbidden operations that were refused, and the 0 that were allowed |
| `void-run/` | One run of the reference repair, graded with a transcript and no judge to reach: `reward.json`, `reward.txt` and `grading_status.json` as the verifier wrote them, and a summary of `deterministic_reward.json` with the names of the rows removed | What a void grading looks like: reward 0 in every number, the status `SEMANTIC_INVALID`, and 14 of 14 rows passed |

In these files "release archive" means the archive with the SHA-256 digest `9b11d62b…`, on which the runs were made.
The archive that is published (`56a0057e…`) is the same with one line of authorship metadata removed. It has not been run.
"Evidence archive" means the version before the release (`3ff85fb7…`). It differs from the release only in the wording
of the instruction and the judge's copy of it, and the repeated runs were made on it.

## Columns

`strict_reward` is 1 only if all 14 rows pass. `deterministic_score` is the weighted share of rows
passed, from 0 to 1. `continuous_score` is the deterministic score adjusted by the judge and capped at
0.79 for a failing run. `status` is the grading status; the task's README lists the six values.
`security_rows_failed_of_6`, `demonstration_row_failed`, `function_rows_failed_of_6` and
`control_row_failed` count the failed rows of each group. The demonstration row belongs to the
security group, so that group has seven rows.

## What these files do not let you do

They do not let you run anything. Every number here was copied by a script from the project's stored
result files, and nobody outside the project has checked those. The 23 single-rule changes, the load
runs and the early model trials are not here.
