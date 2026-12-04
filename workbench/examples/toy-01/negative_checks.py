"""Phase 1's two negative checks: a run that must be refused, and is.

    cd workbench/run
    uv run python ../examples/toy-01/negative_checks.py ../../out/toy-01 [--offline]

CASE_DIR is what make_case.py wrote. Each check runs `run-episode` in-process
on a copy of the Opus manifest, with results in a fresh temporary folder, and
passes only if the run is refused (exit 2) for the expected reason:

1. world: an extra file in the claim folder's tar is refused at preflight, by
   world invariant 2 (03 §7). Offline: it stops before Docker and the model,
   so it runs anywhere (placeholder proxy values are set if none are).
2. tools: the office environment's sheets server left out of `/apps` is refused
   at the tool check (05 §2). Needs Docker and the built image; the agent never
   starts. Skipped with --offline.
"""

import argparse
import contextlib
import gzip
import io
import os
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

from run import cli, servers

CLAIM = "TOY-2026-0001"
MANIFEST = "episode.opus.yaml"


def refused(manifest: Path, results: Path, expect: str) -> bool:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main([str(manifest), "--results", str(results)])
    message = err.getvalue().strip()
    print(f"  exit {code}: {message}")
    return code == 2 and expect in message


def add_file(tar_path: Path, name: str, data: bytes) -> None:
    """Rewrite a gzip tar with one more file."""
    with tarfile.open(tar_path, "r:gz") as tar:
        members = [(m, tar.extractfile(m).read() if m.isfile() else None)
                   for m in tar.getmembers()]
    with (open(tar_path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz,
          tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar):
        for m, body in members:
            tar.addfile(m, io.BytesIO(body) if body is not None else None)
        info = tarfile.TarInfo(name)
        info.size, info.mode = len(data), 0o644
        tar.addfile(info, io.BytesIO(data))


def check_world(case: Path, tmp: Path) -> bool:
    print("1. an extra file in the claim folder is refused at preflight")
    copy = tmp / "case-extra-file"
    shutil.copytree(case, copy)
    add_file(copy / "filesystem.tar.gz", f"claims/{CLAIM}/notes.txt", b"not a record\n")
    for key in ("LITELLM_PROXY_API_BASE", "LITELLM_PROXY_API_KEY"):
        os.environ.setdefault(key, "placeholder-never-used")
    return refused(copy / MANIFEST, tmp / "results-1", "notes.txt")


def check_tools(case: Path, tmp: Path) -> bool:
    print("2. a server left out of /apps is refused at the tool check")
    real = servers.mcp_config

    def without_sheets(setting: str) -> dict:
        config = real(setting)
        config["mcpServers"].pop("sheets")
        return config

    servers.mcp_config = without_sheets
    try:
        return refused(case / MANIFEST, tmp / "results-2", "the live tools differ")
    finally:
        servers.mcp_config = real


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("case", type=Path, help="the folder make_case.py wrote")
    p.add_argument("--offline", action="store_true", help="run check 1 only (no Docker)")
    args = p.parse_args()
    case = args.case.resolve()
    with tempfile.TemporaryDirectory(prefix="wb-negative-") as t:
        tmp = Path(t)
        results = {"world": check_world(case, tmp)}
        if not args.offline:
            results["tools"] = check_tools(case, tmp)
    for name, ok in results.items():
        print(f"{name}: {'PASS (refused as expected)' if ok else 'FAIL'}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
