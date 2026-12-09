"""Bundle a saved eval run into the cockpit's demo examples (agent/service_desk/demo_data/).

The agent's Docker build context is agent/, so the run outputs and dev threads are copied into the
package once, here, instead of at build time. Only threads and the tickets the agent returned are
kept: no gold labels, and no "how we decided" records (the eval run did not record them).

Usage (from the repo root): python scripts/build_cockpit_seed.py [--run dev60-backend-checkpoint]
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "agent" / "service_desk" / "demo_data"


def build(run_id, threads_dir="dev/labelled/threads"):
    run = ROOT / "eval" / "runs" / run_id
    config = json.loads((run / "config.json").read_text())
    examples = []
    for out_path in sorted((run / "outputs").glob("*.json")):
        result = json.loads(out_path.read_text())
        if result.get("http_status") != 200 or not result.get("output"):
            continue
        thread = json.loads((ROOT / threads_dir / out_path.name).read_text())
        examples.append({"thread": thread, "ticket": result["output"], "latency_ms": result.get("latency_ms")})
    agent = config.get("agent_config") or {}
    return {
        "about": f"Saved demo examples: dev threads and the tickets the agent returned in eval run {run_id}. "
                 "No gold labels and no decision records. Rebuild with scripts/build_cockpit_seed.py.",
        "run_id": run_id, "git_commit": config.get("git_commit"), "run_started_at": config.get("started_at"),
        "model": agent.get("llm_model"), "prompt_sha256": agent.get("prompt_sha256"),
        "tool_failure_settings": config.get("tools_failure_settings"),
        "examples": examples,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", default="dev60-backend-checkpoint")
    a = ap.parse_args()
    bundle = build(a.run)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{a.run.replace('-', '_')}.json"
    path.write_text(json.dumps(bundle, ensure_ascii=False, indent=1) + "\n")
    print(f"wrote {path.relative_to(ROOT)}: {len(bundle['examples'])} examples")


if __name__ == "__main__":
    main()
