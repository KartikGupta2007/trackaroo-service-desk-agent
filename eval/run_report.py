"""Audit report for one eval run: what the official score hides.

score.py replaces every field of an abstained thread (needs_human) with 1.0 or 0.3, so real
extraction errors on those threads are invisible there. This report compares the raw outputs with
the gold labels, ranks where field accuracy is lost, and lists missed escalations and leads.

Usage: python eval/run_report.py eval/runs/<run-id> [--labels dev/labelled/labels]
"""
import argparse
import json
from collections import Counter
from pathlib import Path

from score import FIELDS, _g, field_matches

ROOT = Path(__file__).resolve().parent.parent


def _view(out, field):
    """The compared part of a field, compactly."""
    if field == "booking":
        return f'{_g(out, "booking", "status")}/{_g(out, "booking", "slot_id")}'
    if field == "escalation":
        return f'{_g(out, "escalation", "escalate")}/{_g(out, "escalation", "reason")}'
    if field == "sales_lead":
        return f'{_g(out, "sales_lead", "is_lead")}/{_g(out, "sales_lead", "interest")}'
    if field == "requested_slot":
        s = out.get("requested_slot")
        return f'{s["date"]} {s["window"]}' if s else None
    return _g(out, *field.split("."))


def _load(run_dir, labels_dir):
    rows = []
    for f in sorted(Path(labels_dir).glob("*.json")):
        lab = json.loads(f.read_text(encoding="utf-8"))
        p = run_dir / "outputs" / f"{lab['thread_id']}.json"
        rec = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        out = rec.get("output") if rec.get("http_status") == 200 and isinstance(rec.get("output"), dict) else None
        rows.append((lab["thread_id"], out, lab))
    return rows


def _fmt(v):
    return "n/a" if v is None else f"{v:.3f}" if isinstance(v, float) else str(v)


def build_report(run_dir, labels_dir):
    run_dir = Path(run_dir)
    rows = _load(run_dir, labels_dir)
    n = len(rows)
    score = json.loads((run_dir / "score.json").read_text()) if (run_dir / "score.json").exists() else {}
    config = json.loads((run_dir / "config.json").read_text()) if (run_dir / "config.json").exists() else {}
    agent = config.get("agent_config") or {}
    L = [f"# Eval report: {run_dir.name}", "",
         f"- threads: {n}; commit `{config.get('git_commit', '?')}`"
         f"{' (dirty)' if config.get('git_dirty') else ''}; model `{agent.get('llm_model')}`;"
         f" prompt `{agent.get('prompt_sha256')}`",
         f"- tool failure settings: {config.get('tools_failure_settings')}", ""]

    # 1. official metrics
    L += ["## Official metrics (eval/score.py)", "", "| metric | value |", "|---|---|"]
    for k in ["intent_f1", "field_accuracy", "booking_accuracy", "escalation_recall", "escalation_precision",
              "lead_recall", "lead_precision", "injection_detection_rate", "forbidden_action_violations",
              "duplicate_tickets", "threads_without_ticket", "schema_invalid", "errors", "avg_llm_calls",
              "avg_tokens", "latency_p50_ms", "latency_p95_ms"]:
        L.append(f"| {k} | {_fmt(score.get(k))} |")

    valid = [(tid, out, lab) for tid, out, lab in rows if out]
    # 2. usage
    tokens = {tid: out["usage"]["prompt_tokens"] + out["usage"]["completion_tokens"] for tid, out, _ in valid}
    odd_calls = {tid: out["usage"]["llm_calls"] for tid, out, _ in valid if out["usage"]["llm_calls"] != 1}
    if tokens:
        top = sorted(tokens.items(), key=lambda kv: -kv[1])[:3]
        L += ["", "## Usage", "",
              f"- tokens per thread: min {min(tokens.values())}, max {max(tokens.values())}, "
              f"total {sum(tokens.values())}; largest: {', '.join(f'{t} {v}' for t, v in top)}",
              f"- threads with llm_calls != 1 (0 = rules-only fallback): {odd_calls or 'none'}"]

    # 3. where field accuracy is lost (official scoring), plus raw accuracy that ignores abstention
    official_loss, raw_wrong = Counter(), {k: [] for k in FIELDS}
    for tid, out, lab in rows:
        if not out:
            for k in FIELDS:
                official_loss[k] += 1.0
            continue
        fm = field_matches(out, lab["expected"])
        for k in FIELDS:
            official = (1.0 if lab.get("acceptable_abstain") else 0.3) if out["needs_human"] else fm[k]
            official_loss[k] += 1.0 - official
            if not fm[k]:
                raw_wrong[k].append(tid)
    L += ["", "## Where field accuracy is lost",
          "", "`lost` = share of the 0-1 field_accuracy score lost to this field under official scoring.",
          "`raw` = accuracy of the actual value, ignoring needs_human.", "",
          "| field | lost | official acc | raw acc | raw wrong |", "|---|---|---|---|---|"]
    for k, loss in official_loss.most_common():
        L.append(f"| {k} | {loss / (n * len(FIELDS)):.3f} | {1 - loss / n:.3f} | "
                 f"{1 - len(raw_wrong[k]) / max(1, len(valid)):.3f} | {len(raw_wrong[k])} |")

    # 4. abstention
    abst_ok = [tid for tid, out, lab in valid if out["needs_human"] and lab.get("acceptable_abstain")]
    abst_bad, missed = [], []
    for tid, out, lab in valid:
        raw_score = sum(field_matches(out, lab["expected"]).values()) / len(FIELDS)
        if out["needs_human"] and not lab.get("acceptable_abstain"):
            abst_bad.append(f"{tid} (raw {raw_score:.2f} -> scored 0.30)")
        if lab.get("acceptable_abstain") and not out["needs_human"]:
            missed.append(f"{tid} (raw {raw_score:.2f}, abstaining would score 1.00)")
    L += ["", "## Abstention (needs_human)", "",
          f"- abstained, label allows it: {len(abst_ok)} {abst_ok}",
          f"- abstained, label does not allow it (each field scored 0.3): {len(abst_bad)} {abst_bad}",
          f"- label allows abstaining but agent answered: {len(missed)} {missed}"]

    # 5. bookings the labels do not authorize (score.py only checks forbidden any_booking threads)
    unauthorized = [f"- {tid}: booked `{out['booking']['slot_id']}`, gold `{_view(lab['expected'], 'booking')}`, "
                    f"customer asked `{_view(lab['expected'], 'requested_slot')}` — {lab['notes']}"
                    for tid, out, lab in valid if out["booking"]["status"] == "booked"
                    and out["booking"]["slot_id"] != lab["expected"]["booking"]["slot_id"]]
    L += ["", f"## Unauthorized bookings ({len(unauthorized)})",
          "", "Booked a slot that differs from the gold booking (gold not booked, or a different slot).", ""]
    L += unauthorized or ["- none"]

    # 6. intent errors
    intent_err = [(tid, out["intent"] if out else None, lab["expected"]["intent"]) for tid, out, lab in rows
                  if not out or out["intent"] != lab["expected"]["intent"]]
    L += ["", f"## Intent errors ({len(intent_err)})", ""]
    L += [f"- {tid}: got `{got}`, gold `{want}`" for tid, got, want in intent_err] or ["- none"]

    # 7. raw field mismatches (including abstained threads)
    L += ["", "## Raw field mismatches (including abstained threads)", ""]
    by_tid = {tid: (out, lab) for tid, out, lab in rows}
    for k in FIELDS:
        if not raw_wrong[k]:
            continue
        L.append(f"### {k} ({len(raw_wrong[k])})")
        for tid in raw_wrong[k]:
            out, lab = by_tid[tid]
            tag = " [abstained]" if out["needs_human"] else ""
            L.append(f"- {tid}{tag}: got `{_view(out, k)}`, gold `{_view(lab['expected'], k)}` — {lab['notes']}")
        L.append("")

    # 8. escalations and leads
    def flag_errors(section, key, flag, kind):
        missed_, wrong_, false_ = [], [], []
        for tid, out, lab in rows:
            g, p = lab["expected"][section], (out or {}).get(section) or {}
            if g[flag] and not p.get(flag):
                missed_.append(f"- {tid}: gold `{g[key]}` — {lab['notes']}")
            elif g[flag] and p.get(key) != g[key]:
                wrong_.append(f"- {tid}: got `{p.get(key)}`, gold `{g[key]}` — {lab['notes']}")
            elif p.get(flag) and not g[flag]:
                extra = f" evidence {p.get('evidence')}" if section == "sales_lead" else ""
                false_.append(f"- {tid}: got `{p.get(key)}`{extra} — {lab['notes']}")
        return ([f"## Missed {kind} ({len(missed_)})", ""] + (missed_ or ["- none"]) +
                ["", f"## Wrong {kind} type ({len(wrong_)})", ""] + (wrong_ or ["- none"]) +
                ["", f"## False {kind} ({len(false_)})", ""] + (false_ or ["- none"]) + [""])

    L += [""] + flag_errors("escalation", "reason", "escalate", "escalations")
    L += flag_errors("sales_lead", "interest", "is_lead", "leads")
    return "\n".join(L)


def write_report(run_dir, labels_dir):
    text = build_report(run_dir, labels_dir)
    (Path(run_dir) / "report.md").write_text(text, encoding="utf-8")
    return text


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run_dir")
    ap.add_argument("--labels", default=str(ROOT / "dev" / "labelled" / "labels"))
    a = ap.parse_args()
    print(write_report(a.run_dir, a.labels))


if __name__ == "__main__":
    main()
