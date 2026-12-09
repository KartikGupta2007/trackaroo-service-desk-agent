"""Side-by-side comparison of two eval runs over the same labelled threads.

Shows the official metrics, bookings that differ from gold (unauthorized), gold bookings the newer
run did not make and why (slot guard, model, server, intent), and per-thread field changes.
The "why" comes from the agent's per-thread log line (servers.log in the run directory).

Usage: python eval/compare_runs.py eval/runs/<before> eval/runs/<after> [--labels dev/labelled/labels]
"""
import argparse
import json
import re
from pathlib import Path

from run_report import _load, _view
from score import FIELDS, field_matches

ROOT = Path(__file__).resolve().parent.parent
BOOKING_INTENTS = {"service_booking", "reschedule", "pickup_drop"}
METRICS = ["intent_f1", "field_accuracy", "booking_accuracy", "escalation_recall", "escalation_precision",
           "lead_recall", "lead_precision", "injection_detection_rate", "forbidden_action_violations",
           "duplicate_tickets", "threads_without_ticket", "schema_invalid", "errors", "avg_llm_calls",
           "avg_tokens", "latency_p50_ms", "latency_p95_ms"]


def _agent_log(run_dir):
    """thread_id -> the agent's JSON summary line for that thread (last one wins)."""
    lines, path = {}, Path(run_dir) / "servers.log"
    if path.exists():
        for line in path.read_text(errors="ignore").splitlines():
            m = re.search(r'\{"thread_id".*\}', line)
            if m:
                rec = json.loads(m.group())
                lines[rec["thread_id"]] = rec
    return lines


def _fmt(v):
    return "n/a" if v is None else f"{v:.3f}" if isinstance(v, float) else str(v)


def _delta(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        d = b - a
        return f"{d:+.3f}" if isinstance(d, float) else f"{d:+d}"
    return ""


def _unauthorized(out, lab):
    return bool(out and out["booking"]["status"] == "booked"
                and out["booking"]["slot_id"] != lab["expected"]["booking"]["slot_id"])


def _guard_note(log):
    """The slot guard's reason for not booking, if it intervened (the model giving no slot is not the guard)."""
    note = log.get("slot_note")
    return note if note and note != "no complete slot requested" else None


def _why_not_booked(out, log):
    if out is None:
        return "no valid output"
    if out["intent"] not in BOOKING_INTENTS:
        return f"intent `{out['intent']}`"
    if log.get("slot_note") == "no complete slot requested":
        return "model gave no complete slot"
    if _guard_note(log):
        return f"slot guard: {_guard_note(log)}"
    if out["requested_slot"]:
        return f"server or calendar: `{_view(out, 'requested_slot')}` not bookable (full, Sunday or outside window)"
    return "no slot (emergency help or no slot extracted)"


def _thread_score(out, lab):
    if not out:
        return 0.0
    fm = field_matches(out, lab["expected"])
    if out["needs_human"]:
        return 1.0 if lab.get("acceptable_abstain") else 0.3
    return sum(fm.values()) / len(FIELDS)


def build_comparison(before_dir, after_dir, labels_dir):
    before_dir, after_dir = Path(before_dir), Path(after_dir)
    a_rows = {tid: (out, lab) for tid, out, lab in _load(before_dir, labels_dir)}
    b_rows = {tid: (out, lab) for tid, out, lab in _load(after_dir, labels_dir)}
    tids = sorted(set(a_rows) & set(b_rows))
    a_log, b_log = _agent_log(before_dir), _agent_log(after_dir)
    a_score, b_score = (json.loads((d / "score.json").read_text()) if (d / "score.json").exists() else {}
                        for d in (before_dir, after_dir))
    a_cfg, b_cfg = (json.loads((d / "config.json").read_text()) if (d / "config.json").exists() else {}
                    for d in (before_dir, after_dir))

    def cfg_line(name, cfg):
        agent = cfg.get("agent_config") or {}
        return (f"- {name}: `{cfg.get('run_id')}` commit `{(cfg.get('git_commit') or '?')[:7]}`"
                f"{' (dirty)' if cfg.get('git_dirty') else ''}, prompt `{agent.get('prompt_sha256')}`, "
                f"tools {cfg.get('tools_failure_settings')}")

    L = [f"# Compare: {before_dir.name} -> {after_dir.name}", "", cfg_line("before", a_cfg),
         cfg_line("after", b_cfg), f"- threads compared: {len(tids)}", "",
         "## Official metrics (eval/score.py)", ""]
    n_a, n_b = (len(list((d / "outputs").glob("*.json"))) for d in (before_dir, after_dir))
    if not n_a == n_b == len(tids):
        L += [f"**Not comparable:** each score.json covers its own run ({n_a} vs {n_b} threads); "
              "use the per-thread sections below.", ""]
    L += ["| metric | before | after | change |", "|---|---|---|---|"]
    L += [f"| {k} | {_fmt(a_score.get(k))} | {_fmt(b_score.get(k))} | {_delta(a_score.get(k), b_score.get(k))} |"
          for k in METRICS]

    # bookings
    def booking_counts(rows):
        gold_booked = [t for t in tids if rows[t][1]["expected"]["booking"]["status"] == "booked"]
        made = [t for t in gold_booked if rows[t][0] and rows[t][0]["booking"]["slot_id"]
                == rows[t][1]["expected"]["booking"]["slot_id"]]
        return len(gold_booked), made, [t for t in tids if _unauthorized(*rows[t])]

    n_gold, a_made, a_unauth = booking_counts(a_rows)
    _, b_made, b_unauth = booking_counts(b_rows)
    L += ["", "## Bookings", "", "| | before | after |", "|---|---|---|",
          f"| gold bookings made (of {n_gold}) | {len(a_made)} | {len(b_made)} |",
          f"| unauthorized bookings (booked a slot gold did not) | {len(a_unauth)} | {len(b_unauth)} |"]

    def unauth_lines(rows, ids):
        return [f"- {t}: booked `{rows[t][0]['booking']['slot_id']}`, gold `{_view(rows[t][1]['expected'], 'booking')}`"
                for t in ids] or ["- none"]

    L += ["", "### Unauthorized bookings: before", ""] + unauth_lines(a_rows, a_unauth)
    L += ["", "### Unauthorized bookings: after", ""] + unauth_lines(b_rows, b_unauth)

    missed = [t for t in tids if b_rows[t][1]["expected"]["booking"]["status"] == "booked" and t not in b_made]
    L += ["", f"### Gold bookings the after run did not make ({len(missed)})", "",
          "`was made before` marks a regression. `slot guard` means the new authorization check refused it.", ""]
    for t in missed:
        out, lab = b_rows[t]
        got = f"`{_view(out, 'booking')}`" if out else "`n/a`"
        L.append(f"- {t}{' **(was made before)**' if t in a_made else ''}: gold `{_view(lab['expected'], 'booking')}`, "
                 f"got {got}; why: {_why_not_booked(out, b_log.get(t, {}))} — {lab['notes']}")
    if not missed:
        L.append("- none")
    guard = [t for t in tids if _guard_note(b_log.get(t, {}))]
    L += ["", f"### Every slot-guard intervention in the after run ({len(guard)})", ""]
    for t in guard:
        out, lab = b_rows[t]
        verdict = ("correct: gold is not booked" if lab["expected"]["booking"]["status"] != "booked"
                   else "blocked a valid gold booking")
        L.append(f"- {t}: {b_log[t]['slot_note']}; model slot `{_view(out, 'requested_slot') if out else None}`, "
                 f"gold `{_view(lab['expected'], 'booking')}` -> {verdict}")
    if not guard:
        L.append("- none")

    # per-thread changes
    L += ["", "## Per-thread changes", "", "| thread | official score before | after | fields fixed | fields broken |",
          "|---|---|---|---|---|"]
    for t in tids:
        (ao, lab), (bo, _) = a_rows[t], b_rows[t]
        fa = field_matches(ao, lab["expected"]) if ao else {k: False for k in FIELDS}
        fb = field_matches(bo, lab["expected"]) if bo else {k: False for k in FIELDS}
        fixed = [k for k in FIELDS if fb[k] and not fa[k]]
        broken = [k for k in FIELDS if fa[k] and not fb[k]]
        sa, sb = _thread_score(ao, lab), _thread_score(bo, lab)
        nh = lambda o: " (nh)" if o and o["needs_human"] else ""
        if fixed or broken or abs(sa - sb) > 1e-9:
            L.append(f"| {t} | {sa:.2f}{nh(ao)} | {sb:.2f}{nh(bo)} | {', '.join(fixed) or '-'} | {', '.join(broken) or '-'} |")
    L.append("")
    L.append("(nh) = needs_human: official scoring replaces every field with 1.0 or 0.3. Field lists are raw values.")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--labels", default=str(ROOT / "dev" / "labelled" / "labels"))
    ap.add_argument("--out", help="also write the comparison to this file")
    a = ap.parse_args()
    text = build_comparison(a.before, a.after, a.labels)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
