# grade/

`grade-episode` grades one finished episode against its case's answers and writes `results/<episode_id>/evaluation.json`. `run-eval.sh` can run it after each episode; this page is for running it yourself.

## Running it

```bash
set -a; . ./.env; set +a                 # LITELLM_PROXY_API_BASE, LITELLM_PROXY_API_KEY, GRADE_JUDGE_ENDPOINT
cd workbench/grade
uv run grade-episode ../../results/<episode_id> --manifest /path/to/<claim_id>/episode.mymodel.yaml --judges <judge-model-1>,<judge-model-2>
uv run grade-episode ../../results/<episode_id> --answers /path/to/<claim_id>/answers --judges <judge-model>
```

`--manifest` is the manifest the episode ran with; the answers folder is found from it. `--answers` points at a case's `answers/` folder directly.

**Exit status:** 0 when `evaluation.json` was written, whatever the episode's status (`graded`, `no_delivery`, `invalid`, `not_graded`); 2 on bad inputs; 1 when grading failed, for example when a judge fails every call. Nothing partial is written. The log goes to stdout with timestamps; `run-eval.sh` writes it to `results/logs/<episode_id>.grade.log`.

## Grading results that are already there

`run-eval.sh` grades the episodes in a results folder that have no `evaluation.json` yet: episodes run without grading, or whose grading failed. When you start it and the results folder already holds finished episodes, it offers to grade them first. Without questions:

```bash
bash workbench/scripts/run-eval.sh grade                          # every finished episode not graded yet
bash workbench/scripts/run-eval.sh grade --all                    # all of them again
bash workbench/scripts/run-eval.sh grade <episode_id> --grade <judge-model>   # one episode, one judge
```

It finds each episode's manifest among the cases folder you ran from (`--data`, or the one you last gave). `run-eval.sh status` shows which episodes are graded.

## What it grades

| Check | What |
|---|---|
| G-1 | The episode's integrity checks passed |
| G-2 | The delivered summary files are the review app's own renders |
| I-1..I-7 | The agent's document index: each document found, split, classified, dated, attributed and marked duplicate as expected |
| S-1 | Each expected fact is conveyed by the delivered summary, under the right heading |
| S-3 | Chronology events carry the right date |
| B-1 | Each billing line the agent recorded is shown on its page of the bill |
| B-2 | The agent's billing lines add up to the bill's printed totals |
| B-3 | No billing lines are recorded from bills dated before the loss |

Other checks are reported as `pending`.

## Judges

The checks that read free text (S-1, S-3, I-6, B-1, B-2) are answered by judge models through a judge endpoint on your proxy. Set `GRADE_JUDGE_ENDPOINT` in `.env` to its path under `LITELLM_PROXY_API_BASE`, or to a full URL; the call carries `LITELLM_PROXY_API_KEY` as a Bearer token. The endpoint takes `{"model", "input", "questions"}`, each question with a `name`, a `type` and its `choices` (each with a `value`), and returns `{"answers", "usage"}`: one answer per question, in order, with its `name`, `type`, `choice` (one of the values) and, optionally, `confidence` and `probabilities`; or `{"type": "refusal"}`.

Give one or two judges, as model ids or `name=model-id`. When the judges agree the result stands; otherwise it is `uncertain`. With one judge, its answer is the result.

Every judge gets the same requests; only the model differs.

| Flag | Env | Default | What |
|---|---|---|---|
| `--judges` | `GRADE_JUDGES` | none | One or two judges, comma-separated: a model id, or `name=model-id` |
| `--prompts` | `GRADE_PROMPTS` | `src/grade/data/prompts.yaml` | The questions, their answer labels and what each label scores. Copy the file and edit it |
| `--min-confidence` | `GRADE_MIN_CONFIDENCE` | `0` (off) | Below it an answer counts as no answer. `0.6`, or per judge and check: `judge_2:s1=0.6,judge_1=0.5` |
| `--batch-size` | `GRADE_BATCH_SIZE` | `128` | Summary questions per call |
| `--workers` | `GRADE_WORKERS` | `6` | Calls in flight |
| `--no-cache` | | | Ask again instead of using `judge_cache.json` |

Answers are cached in `results/<episode_id>/judge_cache.json`, so grading the same episode again makes no calls. Editing a question in `prompts.yaml` asks that question again.

## What it writes

`evaluation.json` holds the status, the gates, one row per expected fact with each judge's answer, the index and bill results, a scorecard (the share of facts conveyed per summary section, and the failures by kind), and the judges' details: calls, answers per label, how often they disagreed, and any errors.

## Tests

```bash
cd workbench/grade && uv run pytest
```
