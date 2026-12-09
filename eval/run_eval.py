"""Run the agent over a thread set and keep everything needed to audit and reproduce the run.

Writes eval/runs/<run-id>/:
  outputs/<thread_id>.json  raw records, exactly as eval/run_dev.py saves them
  config.json               git commit, the agent's /health config (model, prompt hash, budgets),
                            tool failure settings, thread and label sets
  score.json                the official eval/score.py metrics
  report.md                 eval/run_report.py: raw field mismatches, missed escalations and leads

Start the agent and the mock tools first (scripts/serve_local.sh or docker compose up). Export the
same FAILURE_RATE / MIN_DELAY_MS / MAX_DELAY_MS the mock tools use so the config records them.

Usage: python eval/run_eval.py --run-id dev60-baseline
"""
import argparse
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

from run_report import write_report
from run_dev import run_threads
from score import score

ROOT = Path(__file__).resolve().parent.parent


def _git(*args):
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--agent", default="http://localhost:8000")
    ap.add_argument("--tools", default="http://localhost:8081")
    ap.add_argument("--threads", default="dev/labelled/threads")
    ap.add_argument("--labels", default="dev/labelled/labels")
    a = ap.parse_args()

    run_dir = ROOT / "eval" / "runs" / a.run_id
    if run_dir.exists():
        sys.exit(f"{run_dir} already exists; choose a new --run-id")
    health = requests.get(a.agent.rstrip("/") + "/health", timeout=10).json()
    config = {
        "run_id": a.run_id,
        "started_at": _now(),
        "git_commit": _git("rev-parse", "HEAD"),
        "git_dirty": bool(_git("status", "--porcelain", "--", "agent", "eval", ":(exclude)eval/runs")),
        "agent_url": a.agent,
        "agent_config": health.get("config"),
        "tools_url": a.tools,
        "tools_failure_settings": {k: os.environ.get(k, "unset (mock default)")
                                   for k in ("FAILURE_RATE", "MIN_DELAY_MS", "MAX_DELAY_MS")},
        "threads": a.threads,
        "labels": a.labels,
        "python": platform.python_version(),
    }
    run_dir.mkdir(parents=True)
    (run_dir / "config.json").write_text(json.dumps(config, indent=2))

    run_threads(a.agent.rstrip("/") + "/process", a.tools, ROOT / a.threads, run_dir / "outputs")
    result = score(run_dir / "outputs", ROOT / a.labels, a.tools)
    config["finished_at"] = _now()
    (run_dir / "config.json").write_text(json.dumps(config, indent=2))
    (run_dir / "score.json").write_text(json.dumps(result, indent=2))
    print(write_report(run_dir, ROOT / a.labels))


if __name__ == "__main__":
    main()
