#!/usr/bin/env bash
# Every workbench package's tests and lint, before every merge (R11-2). There is no
# CI here, so this is the gate: nothing merges while it fails.
#
#   bash workbench/scripts/test-all.sh
#
# No Docker, no model, no network beyond what `uv sync --locked` needs. The
# Docker- and proxy-bound checks (review_app_check.py, adjuster_check.py, the second
# half of negative_checks.py) stay manual; see run/README.md. Run it on Linux or
# macOS (the team's Linux instance).
set -uo pipefail

workbench="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
packages=(taxonomy assessment client run)
failed=()

step() {  # step <package> <label> <command...>
  local pkg="$1" label="$2"; shift 2
  local out; out="$(cd "$workbench/$pkg" && "$@" 2>&1)"; local code=$?
  # pytest exits 5 when a package has no tests yet; that isn't a failure.
  if [[ $code -eq 0 || ( $label == tests && $code -eq 5 ) ]]; then
    printf '  ok    %-11s %-6s %s\n' "$pkg" "$label" "$(grep -E 'passed|no tests ran|current' <<<"$out" | tail -n1)"
  else
    printf '  FAIL  %-11s %-6s\n' "$pkg" "$label"; sed 's/^/        /' <<<"$out" | tail -n 30
    failed+=("$pkg $label")
  fi
}

for pkg in "${packages[@]}"; do
  step "$pkg" sync  uv sync --locked --quiet
  step "$pkg" tests uv run --locked pytest -p no:warnings
  step "$pkg" lint  uv run --locked ruff check --quiet .
done
step taxonomy fresh uv run --locked python -m taxonomy.build --check

echo
if ((${#failed[@]})); then
  echo "FAILED: ${failed[*]}"; exit 1
fi
echo "all packages pass"
