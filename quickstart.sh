#!/usr/bin/env bash
# Quick start: the interactive benchmark runner. Same commands as
# workbench/scripts/run-eval.sh (run, prepare, status, logs, help).
exec bash "$(dirname "${BASH_SOURCE[0]}")/workbench/scripts/run-eval.sh" "$@"
