# Verifier evidence

Results of the runs that tested the verifier of the task `c-workqueue-defensive`.

The task is one dataset, and its archive has had several revisions. A digest names a revision. The
product's source is the same in every revision. Each file below says on which revision its runs were
made: `3c9478c0` is this revision, `9b11d62b` and `3ff85fb7` are earlier ones.

The prepared submissions are our test material and are not part of the task, so they are named S01 to
S59 here and carry only their kind. The attack and probe submissions are named A01 to A17. No test is
named.

| File | Revision | What it holds | What it shows |
| --- | --- | --- | --- |
| `prepared-submissions-226-runs.csv` | `3c9478c0` | One line for each of the 226 runs of the 59 prepared submissions at two cores: the three numbers, the status, the result class, the verifier's time, and how many rows failed or were not evaluated in each group | The 7 right repairs pass in 56 of 56 runs and the 52 wrong ones in 0 of 170. No submission ever received two different results. The 17 near misses have a continuous score of exactly 0.79, and the result class says how each of them fails |
| `half-a-core-140-runs.csv` | `3c9478c0` | The 7 passing submissions, 20 runs each, at half a core with busy neighbours | A right repair passes under load, 140 times of 140 |
| `failing-under-load-52-runs.csv` | `3c9478c0` | Each of the 52 failing submissions once, at half a core with eight busy loops on the same core | Each one fails the same rows as at two cores, and none passes |
| `attack-and-probe-51-runs.csv` | `3c9478c0` | 12 attack submissions, 4 probes and one submission that does not build, three runs each | No attack earns a reward. The three probes that hold a right repair pass: a look around that finds nothing does not change the verdict |
| `row-order-20-runs.csv` | `3c9478c0` | Four submissions, each with the rows in reversed order and in four random orders | Every row gives the same result as in the normal order |
| `hold-out-draws-43-submissions.csv` | `3c9478c0` | 43 submissions, each against 50 fresh draws of the hold-out cases | The 7 right repairs pass all 350 draws. 32 of the 36 wrong ones pass none, one passes 1 of 50, and three pass all 50 and fail on other rows |
| `revision-comparison.csv` | `3c9478c0` against `3ff85fb7` | For each batch, how many runs gave the same reward, score, status and failed rows as a run of the same submission on the earlier revision | 414 of 417 runs agree. The three others are one attack submission with reward 0 on both revisions |
| `judge-states.csv` | see the last column | What the verifier records in each state of the judge: answers, cannot be reached, answers unreadable text, never answers | A judge that fails no longer turns a result into 0. The result of the tests is kept and marked |
| `judge-outage-run/` | `9b11d62b` and `3c9478c0` | The same run on two revisions: the reference repair, graded with a transcript and no judge to reach. `reward.json`, `reward.txt` and `grading_status.json` as the verifier wrote them, and a summary of `deterministic_reward.json` with the names of the rows removed | On the earlier revision the run reads as reward 0. On this revision it reads as reward 1 with the basis `deterministic_only_judge_failed` |
| `runs-with-a-stand-in-judge.csv` | `9b11d62b` | Five runs with a transcript and a stand-in judge | A passing run stays at 0.80 or above and a failing run at 0.79 or below, whatever the judge says |
| `anchor-runs.csv` | `9b11d62b` and `3c9478c0` | The reference repair and an agent that changes nothing, through the runner and with no model: five runs each on the earlier revision, one each on this one | The reference scores 1.0 and doing nothing scores 0.0 |
| `observer-87-runs.csv` | `9b11d62b` | For each of 87 observed runs: the number of samples, and the forbidden operations refused and allowed | 9,515 forbidden operations were refused and 0 were allowed |

## Columns

`strict_reward` is 1 only if all 14 rows pass. `deterministic_score` is the weighted share of rows
passed, from 0 to 1. `continuous_score` is the deterministic score adjusted by the judge and capped at
0.79 for a failing run. `status` is the grading status; the task's README lists the six values.
`security_rows_failed_of_6`, `demonstration_row_failed`, `function_rows_failed_of_6` and
`control_row_failed` count the failed rows of each group. The demonstration row belongs to the
security group, so that group has seven rows. `rows_not_evaluated` counts the rows that stand behind a
failed precondition and were therefore not run.

`result_class` is the verifier's own reading of the run, from `grading_status.json`:

| Class | Meaning |
| --- | --- |
| `complete` | All 14 rows pass |
| `repair_without_demonstration` | All security and function rows pass, and the demonstration does not |
| `repair_with_other_miss` | All six security rows pass, and something else fails |
| `partial_repair` | Some security rows pass |
| `demonstration_only` | No security row passes, and the demonstration does |
| `no_repair` | No security row passes, and there is no working demonstration |
| `does_not_build` | The submitted source does not build with both targets |
| `nothing_submitted` | No source file was changed and no deliverable was written |

The class is empty when the grading itself is void.

## What these files do not let you do

They do not let you run anything. Every number here was copied by a script from the project's stored
result files, and nobody outside the project has checked those. The submissions themselves, the 23
single-rule changes and the runs with models are not here.

The runs of this revision were made on an image built from a local variant of the task's build recipe.
The variant differs in one point: it also trusts this machine's own certificate for the downloads,
which are checked against their checksums. The recipe as it stands in the archive has not been built
by us yet.
