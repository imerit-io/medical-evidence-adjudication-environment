#!/usr/bin/env bash
# run-eval.sh: run the claim-review benchmark on the released cases (Linux, Docker).
#
# For people: run it and answer a few questions (Enter keeps the [default]).
#   bash workbench/scripts/run-eval.sh
#
# For agents and scripts: the same, with no prompts.
#   run-eval.sh run      --data DIR --model ID [--model ID ...] --adjuster ID
#                        [--image sha256:<id>] [--cases ID,ID] [--results DIR]
#                        [--grade JUDGE[,JUDGE]]   grade each episode as it ends (one or two judges)
#   run-eval.sh prepare  (same flags)   write and validate the manifests only
#   run-eval.sh status   [--results DIR]
#   run-eval.sh logs     [EPISODE_ID]   follow the run, or one episode
#   run-eval.sh grade    [EPISODE_ID ...] [--all] [--grade JUDGE[,JUDGE]] [--data DIR] [--results DIR]
#                        grade finished episodes that have no grade yet (--all: grade them all again)
#
# Model ids go to your own LiteLLM proxy. The repo root's .env must hold
#   LITELLM_PROXY_API_BASE=https://<your-litellm-proxy>
#   LITELLM_PROXY_API_KEY=<your key>
# and, to grade, the path (under the proxy) or URL of your proxy's judge endpoint:
#   GRADE_JUDGE_ENDPOINT=<path or URL>
#
# Grading writes results/<episode_id>/evaluation.json (log: results/logs/<episode_id>.grade.log).
# Judges are model ids your judge endpoint serves; with one judge, it grades alone.
set -euo pipefail

# The published cases. Empty: the script asks for a folder you downloaded yourself.
HF_DATASET=""

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_PKG="$ROOT/workbench/run"
GRADE_PKG="$ROOT/workbench/grade"
IMAGE_TAG="${WB_IMAGE:-workbench-env:local}"
BASE_TAG="${ENV_IMAGE:-office-environment:local}"
IMAGE_PH='<IMAGE_ID>' MODEL_PH='<MODEL>' ADJUSTER_PH='<ADJUSTER_MODEL>'

DATA="" IMAGE="" ADJUSTER="" CASES="" RESULTS="$ROOT/results"
JUDGES=""  # the grader's judges, comma-separated; empty: no grading
MODELS=() TEMPLATES=() MANIFESTS=()

# --- look ---------------------------------------------------------------------
if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  R=$'\e[0m' B=$'\e[1m' DIM=$'\e[2m' RED=$'\e[31m' GRN=$'\e[32m' YEL=$'\e[33m'
  CYN=$'\e[36m' ORG=$'\e[1;38;5;208m'
else
  R="" B="" DIM="" RED="" GRN="" YEL="" CYN="" ORG=""
fi

banner() {
  cat <<EOF

${ORG}${B}    iMerit Asset Pack - Insurance Personal Injury${R}

EOF
}

# Ctrl-C anywhere: say bye and leave; a background run keeps going.
RUN_PID=""
bye() {
  trap '' INT; [[ -n "${BYE_DONE:-}" ]] && exit 130; BYE_DONE=1
  printf '%s

  %sbye!%s
' "$R" "$ORG" "$R"
  if [[ -n "$RUN_PID" ]] && kill -0 "$RUN_PID" 2>/dev/null; then
    printf '  %sthe run keeps going: bash quickstart.sh logs (follow) or status%s
' "$DIM" "$R"
  fi
  echo; exit 130
}
trap bye INT

ok()   { printf '  %s✓%s %s\n' "$GRN" "$R" "$*"; }
warn() { printf '  %s!%s %s\n' "$YEL" "$R" "$*"; }
bad()  { printf '  %s✗%s %s\n' "$RED" "$R" "$*"; }
info() { printf '  %s\n' "$*"; }
die()  { printf '%srun-eval: %s%s\n' "$RED" "$*" "$R" >&2; exit 1; }

# ask VAR "question" [default]: the question in yellow, the answer typed in cyan.
ask() {
  local __v="$1" __q="$2" __d="${3:-}" __a=""
  local __hint=""; [[ -n "$__d" ]] && __hint=" ${DIM}[$__d]${R}"
  printf '\n  %s?%s %s%s%s%s\n  %s› ' "$YEL$B" "$R" "$YEL$B" "$__q" "$R" "$__hint" "$CYN"
  if [[ -t 0 ]]; then read -r -e __a || true; else read -r __a || true; fi
  printf '%s' "$R"
  printf -v "$__v" '%s' "${__a:-$__d}"
}

# --- remembered answers: the defaults next time --------------------------------
LAST="$RESULTS/.run-eval.last"
L_DATA="" L_MODELS="" L_ADJUSTER="" L_GRADE="" L_JUDGE_1="" L_JUDGE_2=""
load_last() {
  [[ -f "$LAST" ]] || return 0
  while IFS='=' read -r k v; do
    case "$k" in DATA) L_DATA="$v" ;; MODELS) L_MODELS="$v" ;; ADJUSTER) L_ADJUSTER="$v" ;;
      GRADE) L_GRADE="$v" ;; JUDGE_1) L_JUDGE_1="$v" ;; JUDGE_2) L_JUDGE_2="$v" ;; esac
  done < "$LAST"
}
save_last() {
  mkdir -p "$RESULTS"
  printf 'DATA=%s\nMODELS=%s\nADJUSTER=%s\nGRADE=%s\nJUDGE_1=%s\nJUDGE_2=%s\n' "$DATA" \
    "$(IFS=,; echo "${MODELS[*]}")" "$ADJUSTER" "$([[ -n "$JUDGES" ]] && echo y || echo n)" \
    "${JUDGES%%,*}" "$(if [[ "$JUDGES" == *,* ]]; then echo "${JUDGES#*,}"; elif [[ -n "$JUDGES" ]]; then echo n; fi)" > "$LAST"
}

# --- helpers ------------------------------------------------------------------
slug() { echo "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's#^litellm_proxy/##; s#[^a-z0-9]+#-#g; s#^-+|-+$##g'; }
sed_escape() { printf '%s' "$1" | sed -e 's/[\\|&]/\\&/g'; }
case_id() { basename "$(dirname "$1")"; }
image_of() { docker image inspect --format '{{.Id}}' "$1" 2>/dev/null || true; }
split_models() { local IFS=','; read -r -a MODELS <<< "${1// /}"; }

# --- checks -------------------------------------------------------------------
preflight() {  # preflight NEED_DOCKER: one line per check, then stop if any failed
  local need_docker="$1" fail=0 k v
  info "${B}Checking this machine${R}"
  if [[ "$(uname -s)" == Linux ]]; then ok "Linux"; else bad "this runs on Linux only"; exit 1; fi
  if command -v uv >/dev/null; then
    ok "uv $(uv --version 2>/dev/null | awk '{print $2}')"
  else
    bad "uv is not installed: curl -LsSf https://astral.sh/uv/install.sh | sh"; fail=1
  fi
  if (( need_docker )); then
    if ! command -v docker >/dev/null; then
      bad "docker is not installed: https://docs.docker.com/engine/install/"; fail=1
    elif ! v="$(docker version --format '{{.Server.Version}}' 2>/dev/null)" || [[ -z "$v" ]]; then
      bad "docker is installed but not reachable: start it, or add yourself to the docker group"; fail=1
    else
      ok "docker $v, running"
      if docker buildx version >/dev/null 2>&1; then ok "docker buildx"
      else warn "docker buildx is missing: needed only to build the image"; fi
    fi
  fi
  if [[ -f "$ROOT/.env" ]]; then
    set -a; . "$ROOT/.env"; set +a
    for k in LITELLM_PROXY_API_BASE LITELLM_PROXY_API_KEY; do
      if [[ -n "${!k:-}" ]]; then ok "$k in .env"; else bad "$k is missing from $ROOT/.env"; fail=1; fi
    done
  else
    bad "no $ROOT/.env: add LITELLM_PROXY_API_BASE and LITELLM_PROXY_API_KEY for your LiteLLM proxy"; fail=1
  fi
  (( fail == 0 )) || die "fix the items marked ✗ and run again"
}

find_templates() {
  [[ -d "$DATA" ]] || return 1
  DATA="$(cd "$DATA" && pwd)"
  mapfile -t TEMPLATES < <(find "$DATA" -name episode.yaml -type f | sort)
  (( ${#TEMPLATES[@]} ))
}

download_hf() {
  DATA="$ROOT/data/release"
  if find_templates 2>/dev/null; then ok "cases already downloaded to $DATA"; return; fi
  info "downloading ${B}$HF_DATASET${R} to $DATA"
  uvx --from huggingface_hub hf download "$HF_DATASET" --repo-type dataset --local-dir "$DATA" \
    || die "download failed: if the dataset is gated, run 'uvx --from huggingface_hub hf auth login' first"
}

select_cases() {  # --cases ID,ID (commands only)
  [[ -z "$CASES" || "$CASES" == all ]] && return 0
  local picked=() w t hit
  for w in ${CASES//,/ }; do
    hit=""; for t in "${TEMPLATES[@]}"; do [[ "$(case_id "$t")" == "$w" ]] && hit="$t"; done
    [[ -n "$hit" ]] || die "no case $w under $DATA"
    picked+=("$hit")
  done
  TEMPLATES=("${picked[@]}")
}

check_models() {
  local m s; declare -A seen=()
  (( ${#MODELS[@]} )) || { warn "give at least one agent model"; return 1; }
  for m in "${MODELS[@]}"; do
    s="$(slug "$m")"
    [[ -n "$s" ]] || { warn "model id $m gives an empty name"; return 1; }
    [[ -z "${seen[$s]:-}" ]] || { warn "$m and ${seen[$s]} give the same name ($s)"; return 1; }
    seen[$s]="$m"
  done
}

check_image() {
  IMAGE="sha256:${IMAGE#sha256:}"
  [[ "$IMAGE" =~ ^sha256:[0-9a-f]{64}$ ]] || { warn "an image id is sha256: plus 64 hex characters"; return 1; }
  [[ -n "$(image_of "$IMAGE")" ]] || { warn "no local image $IMAGE"; return 1; }
}

# --- building the image ---------------------------------------------------------
built_on() { docker image inspect --format '{{.Created}}' "$1" 2>/dev/null | cut -c1-16 | tr T ' '; }
build_image() {  # build_image [full]: the base if missing (or full: always, no cache), then workbench-env
  mkdir -p "$RESULTS/logs"
  local full="${1:-}" log why="" args=()
  if [[ -n "$full" ]]; then why="full rebuild, no cache"; args+=(--no-cache)
  elif [[ -z "$(image_of "$BASE_TAG")" ]]; then why="not on this machine"; fi
  if [[ -n "$why" ]]; then
    log="$RESULTS/logs/build-base.log"
    # BASE_IMAGE / APT_MIRROR from the environment, for machines that need a mirror
    [[ -n "${BASE_IMAGE:-}" ]] && args+=(--build-arg "BASE_IMAGE=$BASE_IMAGE")
    [[ -n "${APT_MIRROR:-}" ]] && args+=(--build-arg "APT_MIRROR=$APT_MIRROR")
    info "building the base image ${B}$BASE_TAG${R} ($why; this takes a while; log: $log)"
    DOCKER_BUILDKIT=1 docker build -f "$ROOT/office-environment/environment/Dockerfile" "${args[@]}" \
      -t "$BASE_TAG" "$ROOT/office-environment" 2>&1 | tee "$log"
    (( PIPESTATUS[0] == 0 )) || die "the base image didn't build (see $log)"
    ok "base image $BASE_TAG built"
  else
    ok "reusing the base image $BASE_TAG (built $(built_on "$BASE_TAG")); r rebuilds it"
  fi
  log="$RESULTS/logs/build-env.log"
  info "building ${B}$IMAGE_TAG${R} (log: $log)"
  ENV_IMAGE="$BASE_TAG" WB_IMAGE="$IMAGE_TAG" bash "$ROOT/workbench/docker/env/build.sh" 2>&1 | tee "$log"
  (( PIPESTATUS[0] == 0 )) || die "$IMAGE_TAG didn't build (see $log)"
  IMAGE="$(image_of "$IMAGE_TAG")"
  ok "image $IMAGE_TAG built (${IMAGE:7:12})"
}

# --- manifests and the run ----------------------------------------------------
write_manifests() {
  local t m s out img_e adj_e
  MANIFESTS=()
  img_e="$(sed_escape "$IMAGE")" adj_e="$(sed_escape "$ADJUSTER")"
  for t in "${TEMPLATES[@]}"; do
    grep -q "$IMAGE_PH" "$t" || die "$t has no $IMAGE_PH placeholder: is it a released template?"
    for m in "${MODELS[@]}"; do
      s="$(slug "$m")" out="$(dirname "$t")/episode.$s.yaml"
      sed -e "s|^episode_id: \(.*\)$|episode_id: \1-$s|" \
          -e "s|$IMAGE_PH|$img_e|g" -e "s|$ADJUSTER_PH|$adj_e|g" \
          -e "s|$MODEL_PH|$(sed_escape "$m")|g" "$t" > "$out"
      MANIFESTS+=("$out")
    done
  done
  uv run --project "$RUN_PKG" --quiet python - "${MANIFESTS[@]}" <<'PY' || die "a manifest is invalid (see above)"
import sys
from run import manifest
for path in sys.argv[1:]:
    manifest.load(path)
PY
  ok "${#MANIFESTS[@]} episode(s) ready: ${#TEMPLATES[@]} case(s) × ${#MODELS[@]} model(s)"
}

launch() {
  mkdir -p "$RESULTS/logs"
  RESULTS="$(cd "$RESULTS" && pwd)"
  local stamp queue; stamp="$(date +%Y%m%d-%H%M%S)"
  MAIN_LOG="$RESULTS/logs/run-eval-$stamp.log" queue="$RESULTS/logs/run-eval-$stamp.queue"
  printf '%s\n' "${MANIFESTS[@]}" > "$queue"
  # Own session (setsid), no terminal input: Ctrl-C or a closed terminal doesn't reach the episodes.
  setsid nohup bash -c '
    results="$1" queue="$2" run_pkg="$3" grade_pkg="$4" judges="$5"
    echo "=== code: $(git -C "$run_pkg" log --oneline -1 2>/dev/null || echo unknown)"
    while IFS= read -r man; do
      id="$(sed -n "s/^episode_id: //p" "$man")"
      log="$results/logs/$id.log"
      if [[ -f "$results/$id/episode_result.json" ]]; then echo "skip $id: already has a result"; continue; fi
      if [[ -e "$results/$id" ]]; then echo "skip $id: $results/$id exists without a result (move it away to rerun)"; continue; fi
      echo "=== $(date +%T) start $id  (log: $log)"
      if (cd "$run_pkg" && uv run run-episode "$man" --results "$results") > "$log" 2>&1 < /dev/null; then rc=0; else rc=$?; fi
      echo "=== $(date +%T) end   $id  exit $rc"
      (( rc == 0 )) || { echo "--- last lines of $log:"; tail -n 8 "$log"; echo "---"; }
      if (( rc == 0 )) && [[ -n "$judges" ]]; then  # grade it now; a failure never stops the loop
        glog="$results/logs/$id.grade.log"
        echo "=== $(date +%T) grade $id  (log: $glog)"
        if (cd "$grade_pkg" && uv run grade-episode "$results/$id" --manifest "$man" --judges "$judges") > "$glog" 2>&1 < /dev/null
        then echo "=== $(date +%T) graded $id"; else echo "--- grading $id failed; last lines:"; tail -n 8 "$glog"; echo "---"; fi
      fi
    done < "$queue"
    echo "=== all done"
  ' _ "$RESULTS" "$queue" "$RUN_PKG" "$GRADE_PKG" "$JUDGES" > "$MAIN_LOG" 2>&1 < /dev/null &
  RUN_PID=$!
  echo "$RUN_PID $MAIN_LOG" > "$RESULTS/logs/.current"
  ok "running in the background (pid $RUN_PID); results go to $RESULTS"
  if [[ -n "$JUDGES" ]]; then info "grading each episode with: ${JUDGES//,/ + } (results/<episode>/evaluation.json)"
  else info "not grading"; fi
  info "follow later:  ${B}bash workbench/scripts/run-eval.sh logs${R}"
  info "check status:  ${B}bash workbench/scripts/run-eval.sh status${R}"
}

follow() {  # follow FILE [PID]: ends with the run; Ctrl-C only stops following
  local f="$1" pid="${2:-}"
  info "${DIM}following $f (Ctrl-C to leave; the run keeps going)${R}"
  [[ -n "$pid" ]] && RUN_PID="$pid"
  if [[ -n "$pid" ]]; then tail -n +1 -f --pid="$pid" "$f" || true; else tail -n +1 -f "$f" || true; fi
}

status() {
  [[ -d "$RESULTS" ]] || { info "no results yet in $RESULTS"; return 0; }
  if [[ -f "$RESULTS/logs/.current" ]]; then
    local pid log; read -r pid log < "$RESULTS/logs/.current"
    if kill -0 "$pid" 2>/dev/null; then ok "a run is going (pid $pid), log: $log"; fi
  fi
  python3 - "$RESULTS" <<'PY'
import json, sys
from pathlib import Path
rows = []
for d in sorted(Path(sys.argv[1]).iterdir()):
    if not d.is_dir() or d.name.startswith(".") or d.name == "logs":
        continue
    f = d / "episode_result.json"
    if f.exists():
        r = json.loads(f.read_text())
        ev = d / "evaluation.json"
        graded = json.loads(ev.read_text()).get("status", "?") if ev.exists() else "no"
        rows.append((d.name, r.get("ended_by") or "?", str(len(r.get("deliveries") or [])),
                     str(r.get("integrity")), str(r.get("turns")), graded))
    else:
        rows.append((d.name, "running or failed", "", "", "", ""))
if not rows:
    print("  no episodes yet"); sys.exit()
w = max(len(r[0]) for r in rows)
print(f"  {'episode':<{w}}  {'ended by':<18} {'deliv.':>6}  {'integrity':<10} {'turns':>5}  graded")
for r in rows:
    print(f"  {r[0]:<{w}}  {r[1]:<18} {r[2]:>6}  {r[3]:<10} {r[4]:>5}  {r[5]}")
PY
}

# --- for people -----------------------------------------------------------------
wizard() {
  banner
  load_last
  if offer_grading; then return 0; fi
  preflight 1

  # 1. the cases
  if [[ -n "$HF_DATASET" ]]; then download_hf
  else
    while :; do
      ask DATA "Cases folder (the one you downloaded)" "$L_DATA"
      DATA="${DATA/#\~/$HOME}"
      find_templates && break
      warn "no cases under '${DATA}' (each case folder holds an episode.yaml)"
    done
  fi
  ok "${#TEMPLATES[@]} case(s) in $DATA"

  # 2. the image: ask first; check, take an id, or build
  local a found
  found="$(image_of "$IMAGE_TAG")"
  ask a "Do you already have the workbench image? (c = check for me, y = yes, n = build it, r = rebuild all, base too, no cache)" c
  case "$a" in
    [Yy]*)
      while :; do
        ask IMAGE "Image id (sha256:...)" "$found"
        check_image && break
      done
      ok "image ${IMAGE:7:12}" ;;
    [Nn]*)
      build_image ;;
    [Rr]*)
      build_image full ;;
    *)
      if [[ -n "$found" ]]; then
        IMAGE="$found"
        ok "found $IMAGE_TAG (${IMAGE:7:12}), built $(built_on "$IMAGE")"
      else
        warn "no $IMAGE_TAG image on this machine"
        ask a "Build it now? (y/n, n to give an image id instead)" y
        if [[ "$a" =~ ^[Yy] ]]; then build_image
        else
          while :; do ask IMAGE "Image id (sha256:...)"; check_image && break; done
          ok "image ${IMAGE:7:12}"
        fi
      fi ;;
  esac

  # 3. the models
  info "${DIM}model ids are the names your LiteLLM proxy serves, e.g. litellm_proxy/<model-name>${R}"
  while :; do
    local line; ask line "Agent model(s), comma-separated" "$L_MODELS"
    split_models "$line"; check_models && break
  done
  while [[ -z "$ADJUSTER" ]]; do ask ADJUSTER "Adjuster model (a small, cheap one)" "$L_ADJUSTER"; done

  # 4. the grader
  local g=n
  if [[ -n "${GRADE_JUDGE_ENDPOINT:-}" ]]; then ask g "Grade each episode when it ends? (y/n)" "${L_GRADE:-y}"
  else info "${DIM}no GRADE_JUDGE_ENDPOINT in .env, so no grading${R}"; fi
  if [[ "$g" =~ ^[Yy] ]]; then
    ask_judges
  else
    JUDGES=""
    info "not grading; grade later: bash workbench/scripts/run-eval.sh grade --grade <judge model>[,<judge model>]"
  fi

  echo
  write_manifests
  save_last

  # 5. go
  local go; ask go "Run ${#MANIFESTS[@]} episode(s) now? (y/n)" y
  if [[ "$go" =~ ^[Yy] ]]; then
    launch
    follow "$MAIN_LOG" "$RUN_PID"
    status
  else
    info "not running; the manifests are next to each case's episode.yaml"
  fi
}

# --- grading finished episodes -------------------------------------------------------
need_judge_endpoint() {  # grading asks the proxy's judge endpoint, which .env names
  [[ -n "${GRADE_JUDGE_ENDPOINT:-}" ]] ||
    die "grading needs GRADE_JUDGE_ENDPOINT in $ROOT/.env: the path (under the proxy) or URL of your proxy's judge endpoint"
}

ask_judges() {  # sets JUDGES from two questions; "n" for judge 2 grades with judge 1 alone
  local j1="" j2=""
  need_judge_endpoint
  info "${DIM}judges are model ids your judge endpoint serves (GRADE_JUDGE_ENDPOINT in .env)${R}"
  while [[ -z "$j1" ]]; do ask j1 "Judge model 1" "${L_JUDGE_1:-}"; j1="${j1// /}"; done
  ask j2 "Judge model 2 (n: grade with judge 1 alone)" "${L_JUDGE_2:-n}"
  j2="${j2// /}"; [[ "$j2" =~ ^[Nn]$ ]] && j2=""
  JUDGES="$j1${j2:+,$j2}"
  if [[ -n "$j2" ]]; then ok "grading with two judges: $j1 + $j2"
  else warn "grading with one judge ($j1): its answers stand unchecked by a second judge"; fi
}

# finished_episodes all|missing: episode ids with a result (not a kept first attempt), and,
# for "missing", no evaluation.json yet
finished_episodes() {
  local d
  [[ -d "$RESULTS" ]] || return 0
  for d in "$RESULTS"/*/; do
    d="${d%/}"
    [[ -f "$d/episode_result.json" && "$(basename "$d")" != *.attempt-* ]] || continue
    [[ "$1" == all || ! -f "$d/evaluation.json" ]] && basename "$d"
  done
  return 0
}

find_manifest() {  # find_manifest EPISODE_ID: the manifest it ran with, among the cases in $DATA
  [[ -d "$DATA" ]] || return 1
  grep -rlx --include='episode.*.yaml' "episode_id: $1" "$DATA" 2>/dev/null | head -n 1
}

# grade_existing ID...: one at a time, in the foreground; each log to results/logs/<id>.grade.log
grade_existing() {
  local id man glog n=0 failed=0
  mkdir -p "$RESULTS/logs"
  for id in "$@"; do
    n=$((n + 1))
    glog="$RESULTS/logs/$id.grade.log"
    if [[ ! -f "$RESULTS/$id/episode_result.json" ]]; then
      warn "$id: no finished episode in $RESULTS; skipped"; failed=$((failed + 1)); continue
    fi
    man="$(find_manifest "$id" || true)"
    if [[ -z "$man" ]]; then
      warn "$id: no manifest with this episode_id under ${DATA:-the cases folder}; skipped"
      failed=$((failed + 1)); continue
    fi
    info "[$n/$#] grading $id  (log: $glog)"
    if (cd "$GRADE_PKG" && uv run grade-episode "$RESULTS/$id" --manifest "$man" --judges "$JUDGES") \
        > "$glog" 2>&1 < /dev/null; then
      ok "$id: $(grep -o 'status: [a-z_]*' "$glog" | tail -n 1)"
    else
      failed=$((failed + 1))
      warn "$id: grading failed; last lines of $glog:"; tail -n 8 "$glog" | sed 's/^/    /'
    fi
  done
  (( failed == 0 )) && ok "graded $n episode(s)" || warn "$failed of $n episode(s) not graded"
  return 0
}

# offer_grading: at the wizard's start, offer to grade results already here. 0 when it graded.
offer_grading() {
  local missing all a
  [[ -n "${GRADE_JUDGE_ENDPOINT:-}" ]] || return 1  # nothing to grade with
  mapfile -t missing < <(finished_episodes missing)
  mapfile -t all < <(finished_episodes all)
  (( ${#all[@]} )) || return 1
  info "$RESULTS has ${#all[@]} finished episode(s): ${#missing[@]} not graded yet"
  ask a "Grade them now instead of starting a run? (m = the ones not graded, a = all of them again, n = no)" \
    "$( (( ${#missing[@]} )) && echo m || echo n)"
  case "$a" in
    [Mm]*) (( ${#missing[@]} )) || { ok "nothing to grade"; return 0; }; set -- "${missing[@]}" ;;
    [Aa]*) set -- "${all[@]}" ;;
    *) return 1 ;;
  esac
  while :; do
    ask DATA "Cases folder the episodes ran from (the one with their episode.yaml)" "$L_DATA"
    DATA="${DATA/#\~/$HOME}"
    find_templates && break
    warn "no cases under '${DATA}'"
  done
  ask_judges
  grade_existing "$@"
  # keep the remembered run answers: this path asks only for the cases folder and the judges
  (( ${#MODELS[@]} )) || split_models "$L_MODELS"
  [[ -n "$ADJUSTER" ]] || ADJUSTER="$L_ADJUSTER"
  save_last
  status || true
  return 0
}

grade_cmd() {  # run-eval.sh grade [EPISODE_ID ...] [--all] [flags]
  local ids=() all=0
  while (( $# )); do
    case "$1" in
      --all) all=1; shift ;;
      --*) break ;;
      *) ids+=("$1"); shift ;;
    esac
  done
  parse_flags "$@"
  load_last
  if [[ -f "$ROOT/.env" ]]; then set -a; . "$ROOT/.env"; set +a; fi  # the proxy and the judge endpoint
  [[ -n "$DATA" ]] || DATA="$L_DATA"
  [[ -n "$DATA" ]] && find_templates || die "give --data DIR (the cases folder the episodes ran from)"
  [[ -n "$JUDGES" ]] || JUDGES="${L_JUDGE_1:-}"$(
    j2="${L_JUDGE_2:-}"; [[ -z "$j2" || "$j2" =~ ^[Nn]$ ]] || echo ",$j2")
  [[ -n "$JUDGES" && "$JUDGES" != ,* ]] || die "give --grade JUDGE[,JUDGE] (the judge model ids)"
  need_judge_endpoint
  if (( ! ${#ids[@]} )); then
    if (( all )); then mapfile -t ids < <(finished_episodes all); else mapfile -t ids < <(finished_episodes missing); fi
  fi
  (( ${#ids[@]} )) || { ok "nothing to grade in $RESULTS"; return 0; }
  info "grading ${#ids[@]} episode(s) with: ${JUDGES//,/ + }"
  grade_existing "${ids[@]}"
}

# --- for agents -----------------------------------------------------------------
parse_flags() {
  while (( $# )); do
    case "$1" in
      --data) DATA="$2"; shift 2 ;;
      --image) IMAGE="$2"; shift 2 ;;
      --model) MODELS+=("$2"); shift 2 ;;
      --adjuster) ADJUSTER="$2"; shift 2 ;;
      --grade) JUDGES="${2// /}"; shift 2 ;;
      --cases) CASES="$2"; shift 2 ;;
      --results) RESULTS="$2"; LAST="$RESULTS/.run-eval.last"; shift 2 ;;
      *) die "unknown option $1 (see: run-eval.sh help)" ;;
    esac
  done
}

batch() {  # batch run|prepare
  local mode="$1" run=0; [[ $mode == run ]] && run=1
  preflight "$run"
  [[ -n "$DATA" || -z "$HF_DATASET" ]] || download_hf
  [[ -n "$DATA" ]] || die "give --data DIR"
  find_templates || die "no cases under $DATA"
  select_cases
  if [[ -z "$IMAGE" ]] && (( run )); then IMAGE="$(image_of "$IMAGE_TAG")"; fi
  [[ -n "$IMAGE" ]] || die "give --image sha256:<id> (or build $IMAGE_TAG)"
  if (( run )); then check_image || die "bad --image"
  else IMAGE="sha256:${IMAGE#sha256:}"; [[ "$IMAGE" =~ ^sha256:[0-9a-f]{64}$ ]] || die "bad --image"; fi
  check_models || die "give --model ID (one per model)"
  [[ -n "$ADJUSTER" ]] || die "give --adjuster ID"
  [[ -z "$JUDGES" ]] || need_judge_endpoint
  write_manifests
  (( run )) && launch
  return 0
}

cmd="${1:-}"
case "$cmd" in
  "")          [[ -t 0 ]] || die "no terminal: use a command (run-eval.sh help)"; wizard ;;
  wizard)      shift; parse_flags "$@"; wizard ;;  # the questions without a terminal check
  run|prepare) shift; parse_flags "$@"; batch "$cmd" ;;
  status)      shift; parse_flags "$@"; status ;;
  grade)       shift; grade_cmd "$@" ;;
  logs)        shift; ep=""; if [[ -n "${1:-}" && "$1" != --* ]]; then ep="$1"; shift; fi; parse_flags "$@"
               if [[ -n "$ep" ]]; then follow "$RESULTS/logs/$ep.log"
               elif [[ -f "$RESULTS/logs/.current" ]]; then read -r pid log < "$RESULTS/logs/.current"; follow "$log" "$pid"
               else die "no run yet"; fi ;;
  help|-h|--help) awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0" ;;
  *)           die "unknown command $cmd (see: run-eval.sh help)" ;;
esac
