# iMerit Asset Pack - Insurance Personal Injury

[![Hugging Face Dataset](https://img.shields.io/badge/%F0%9F%A4%97%20Hugging%20Face-Dataset-yellow)](https://huggingface.co/datasets/iMerit/asset-pack-insurance-personal-injury)

A harness for running AI agents on realistic office work, and a claim-review benchmark built on it.

In the benchmark, each case is a bodily-injury claim file. The agent gets an assignment email and works the claim in a sandboxed office: it reads the medical records, asks the adjuster for anything missing, fills in the review app and delivers its review. A simulated adjuster answers its mail. Every run saves the agent's full trajectory and the state of the world before and after, ready for evaluation.

| Folder | What it is |
|---|---|
| `office-environment/` | The generic harness: a sandboxed environment container with MCP servers (files, mail, documents and more) and the agent runner. |
| `workbench/` | The claim-review layer on top: the review app, the simulated adjuster, the episode runtime (`run-episode`) and the quick start. See [`workbench/README.md`](workbench/README.md). |
| `quickstart.sh` | The interactive way to run the benchmark. |

## What you need

- **Linux** with **Docker** (and the buildx plugin) and **[uv](https://docs.astral.sh/uv/)**.
- **A [LiteLLM](https://docs.litellm.ai/) proxy** that serves the models you want to test, and one small model for the adjuster.
- **The cases:** the compiled case folders, published on Hugging Face as [iMerit/asset-pack-insurance-personal-injury](https://huggingface.co/datasets/iMerit/asset-pack-insurance-personal-injury). Each case is a folder `<claim_id>/` with an `episode.yaml` template, three world tars and an `answers/` folder.

## Quick start

1. **Get the code.**
   ```bash
   git clone <this repo> && cd <repo>
   ```
2. **Get the cases** from the [Hugging Face dataset](https://huggingface.co/datasets/iMerit/asset-pack-insurance-personal-injury). With the [Hugging Face CLI](https://huggingface.co/docs/huggingface_hub/guides/cli) logged in:
   ```bash
   hf download iMerit/asset-pack-insurance-personal-injury --repo-type dataset --local-dir cases
   ```
3. **Add your proxy's address and key** in `.env` at the repo root:
   ```bash
   LITELLM_PROXY_API_BASE=https://<your-litellm-proxy>
   LITELLM_PROXY_API_KEY=<your key>
   ```
   To grade episodes too, add `GRADE_JUDGE_ENDPOINT=<path or URL>` for your proxy's judge endpoint; see [workbench/grade](workbench/grade/README.md#judges).
4. **Run.**
   ```bash
   bash quickstart.sh
   ```

It checks your machine (Linux, uv, Docker, `.env`), then asks five things:

| Question | What to answer |
|---|---|
| Cases folder | The folder you downloaded from Hugging Face, holding one folder per case |
| Do you already have the workbench image? | `c` to let it check (the default), `y` to give an image id, `n` to build it. Building takes a while the first time |
| Agent model(s) | One or more, comma-separated, as your proxy names them: `litellm_proxy/<model-name>` |
| Adjuster model | A small, cheap model |
| Run now? | `y` |

It runs every case with every model, one episode after another, and follows the log until the run ends. Ctrl-C says bye and leaves; the run keeps going in the background.

Later:

```bash
bash quickstart.sh status    # one line per episode
bash quickstart.sh logs      # follow the run again
```

## What a run gives you

Each episode writes `results/<episode_id>/`:

| File | What's in it |
|---|---|
| `trajectory/trajectory.json` | The agent's full trajectory: every message, tool call and tool result |
| `runner.log` | The agent runner's log |
| `coordinator_log.jsonl` | Every mail between the agent and the adjuster, with the adjuster's decisions |
| `events.jsonl` | Everything the agent did in the review app |
| `snapshots/before.tar.gz`, `after.tar.gz` | The world before and after the run |
| `integrity.json` | Checks that the run stayed inside its sandbox |
| `episode_result.json` | The summary: how it ended, what was delivered, turns, tool calls and tokens |
| `episode_manifest.yaml` | Exactly what was run |

The trajectory, the deliveries and the after-snapshot are what you evaluate an agent on. Each case's `answers/` folder holds the ground truth for that.

`results/logs/` holds one log per episode, the run's own log and the image build logs. Results are never overwritten: a rerun skips episodes that already have one, so move a folder away to run it again.

## Running without the prompts

For agents, CI or repeat runs, the same steps as commands:

```bash
bash quickstart.sh run --data <cases> \
  --model litellm_proxy/<model-a> --model litellm_proxy/<model-b> \
  --adjuster litellm_proxy/<small-model> \
  [--image <image id>] [--cases <claim_id>,<claim_id>] [--results <dir>]
bash quickstart.sh prepare ...    # write and validate the manifests, run nothing
bash quickstart.sh help
```

## Running by hand

What the quick start does, step by step, if you'd rather drive it yourself:

1. **Build the images.** The base image first, then the workbench image on top of it. The last line `build.sh` prints is the image id.
   ```bash
   docker build -f office-environment/environment/Dockerfile -t office-environment:local office-environment
   bash workbench/docker/env/build.sh
   ```
   On a machine that needs a mirror, add `--build-arg BASE_IMAGE=<mirror>/debian:trixie-slim --build-arg APT_MIRROR=<url>` to the first command.
2. **Make a manifest.** Copy a case's template next to itself, then fill in its four fields:
   ```bash
   cp <cases>/<claim_id>/episode.yaml <cases>/<claim_id>/episode.mymodel.yaml
   ```
   - `episode_id`: add a suffix, such as `-mymodel`, so each model gets its own results folder.
   - `environment_image`: replace `<IMAGE_ID>` with the image id, `sha256:<64 hex>`.
   - `agent.model`: replace `<MODEL>` with your model id.
   - `adjuster.model`: replace `<ADJUSTER_MODEL>` with your small model's id.
3. **Run the episode.**
   ```bash
   set -a; . ./.env; set +a
   cd workbench/run
   uv run run-episode /full/path/to/<claim_id>/episode.mymodel.yaml --results ../../results
   ```
   Give the manifest's full path, since the command runs from `workbench/run`.
   It prints `tail -f` lines for the agent and the adjuster. More in [`workbench/run/README.md`](workbench/run/README.md).

## Troubleshooting

| You see | Do this |
|---|---|
| `docker is installed but not reachable` | Start Docker, or add yourself to the `docker` group and log in again |
| `… is missing from .env` | Add both `LITELLM_PROXY_…` lines to `.env` at the repo root |
| `docker buildx is missing` | Install the buildx plugin; it's needed only to build the image |
| The base image build can't reach Debian | Export `BASE_IMAGE` and `APT_MIRROR` for your mirror, then answer `n` (build) again |
| `skip …: already has a result` | That episode ran before. Move `results/<episode_id>/` away to run it again |
| An episode ends with `exit 2` | It was refused before the agent started; the last lines of its log say why |

## License

Apache License 2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). `office-environment/` is a modified version of Archipelago, also under Apache-2.0; its attribution is in [`office-environment/NOTICE`](office-environment/NOTICE).

## Learn more

More about asset packs on the [iMerit website](https://imerit.ai/?page_id=43251&hash=ROTr6Sr741837&preview=true).
