"""Live eval of the race analyst agent (Phase 2) on seeded custom fields.

Usage (from backend/, with Ollama running):
    .venv/bin/python -m scripts.eval_race_agent run --out results/phase2.jsonl
    .venv/bin/python -m scripts.eval_race_agent report --out results/phase2.jsonl

Each field is a random race context (region taken from the course) with 5-12
distinct horses, like a user building a custom race. One agent run per field
is appended to the JSONL as it finishes; re-running skips finished fields.
Runs that failed only because the LLM was unreachable are retried.

values_matched / values_checked is a rough pre-Phase-3 number: for reasons
citing a field present in the pick's predict_field row, does the cited value
match the tool data (numbers within 1%)? Fields outside that row (jockey
stats, race context) are not checked here.
"""

import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

from app.llm.agent import run_agent
from app.llm.client import OllamaClient, ResilientClient
from app.ml import registry

_UNAVAILABLE = "LLM unavailable"


def sample_fields(n: int, seed: int) -> list[tuple[str, dict, list[int]]]:
    rng = random.Random(seed)
    options = registry.get_race_context_options()
    pool = sorted(h["profileId"] for h in registry.search_horses(limit=1_000_000))
    fields = []
    for i in range(n):
        course = rng.choice(options["courses"])
        context = {
            "course": course,
            "going": rng.choice(options["goings"]),
            "race_class": rng.choice(options["classes"]),
            "region": options["courseRegions"][course],
            "surface": rng.choice(options["surfaces"]),
            "distance_category": rng.choice(options["distanceCategories"]),
        }
        fields.append((f"f{i:03d}", context, rng.sample(pool, rng.randint(5, 12))))
    return fields


def value_status(field: str, value, row: dict) -> bool | None:
    """True/False if the cited value can be checked against the row, None if not."""
    if field not in row:
        return None
    actual = row[field]
    if actual is None or value is None:
        return actual is None and value is None
    if isinstance(actual, (int, float)) and not isinstance(actual, bool):
        try:
            return math.isclose(float(value), float(actual), rel_tol=0.01, abs_tol=0.01)
        except (TypeError, ValueError):
            return False
    return str(value).strip().lower() == str(actual).strip().lower()


def _row(field_id: str, profile_ids: list[int], result) -> dict:
    checked = matched = 0
    picks_are_top = None
    if result.preview is not None:
        by_horse = {r["horse"]: r for r in result.model_ranking}
        for pick in result.preview.picks:
            for reason in pick.reasons:
                status = value_status(reason.field, reason.value, by_horse[pick.horse])
                if status is not None:
                    checked += 1
                    matched += status
        picks_are_top = [p.model_rank for p in result.preview.picks] == list(range(1, len(result.preview.picks) + 1))
    return {
        "field_id": field_id,
        "runners": len(profile_ids),
        "status": result.status,
        "fallback_reason": result.fallback_reason,
        "steps": result.steps,
        "repaired": result.repaired,
        "tool_calls": len(result.tool_calls),
        "tool_errors": sum(1 for c in result.tool_calls if not c["ok"]),
        "tools_used": [c["name"] for c in result.tool_calls],
        "values_checked": checked,
        "values_matched": matched,
        "picks_are_top": picks_are_top,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_s": round(result.latency_s, 2),
        "preview": result.preview.model_dump() if result.preview else None,
    }


def _rows(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    latest = {}
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            latest[row["field_id"]] = row
    return list(latest.values())


def done_ids(path: Path) -> set[str]:
    return {r["field_id"] for r in _rows(path) if not str(r.get("fallback_reason") or "").startswith(_UNAVAILABLE)}


def run_all(client, fields, out_path: Path, log=print, max_unavailable: int = 3) -> None:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    finished = done_ids(out_path)
    unavailable_streak = 0
    with out_path.open("a") as handle:
        for field_id, context, profile_ids in fields:
            if field_id in finished:
                continue
            row = _row(field_id, profile_ids, run_agent(client, context, profile_ids))
            handle.write(json.dumps(row) + "\n")
            handle.flush()
            log(f"{field_id}: {row['status']} {row['fallback_reason'] or ''} steps={row['steps']} {row['latency_s']}s")
            unavailable_streak = unavailable_streak + 1 if str(row["fallback_reason"] or "").startswith(_UNAVAILABLE) else 0
            if unavailable_streak >= max_unavailable:
                log("LLM unreachable for several fields in a row; stopping. Re-run to resume.")
                return


def _nearest_rank(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct * len(ordered)) - 1)]


def _reason_kind(reason: str) -> str:
    return reason.split(":")[0].split(" (")[0].strip()


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    calls = sum(r["tool_calls"] for r in rows)
    checked = sum(r["values_checked"] for r in rows)
    ok = [r for r in rows if r["status"] in ("ok", "verified")]  # Phase 2 rows saved "ok"
    latencies = [r["latency_s"] for r in rows]
    return {
        "fields": n,
        "valid_rate": len(ok) / n,
        "repair_rate": sum(1 for r in rows if r["repaired"]) / n,
        "fallback_reasons": dict(Counter(_reason_kind(r["fallback_reason"] or r["status"]) for r in rows if r["status"] not in ("ok", "verified"))),
        "tool_error_rate": sum(r["tool_errors"] for r in rows) / calls if calls else 0.0,
        "mean_steps": statistics.mean(r["steps"] for r in rows),
        "latency_p50": _nearest_rank(latencies, 0.5),
        "latency_p95": _nearest_rank(latencies, 0.95),
        "mean_input_tokens": statistics.mean(r["input_tokens"] for r in rows),
        "mean_output_tokens": statistics.mean(r["output_tokens"] for r in rows),
        "value_match_rate": sum(r["values_matched"] for r in rows) / checked if checked else None,
        "picks_are_top_rate": sum(1 for r in ok if r["picks_are_top"]) / len(ok) if ok else None,
    }


def format_report(s: dict) -> str:
    match = "n/a" if s["value_match_rate"] is None else f"{s['value_match_rate']:.1%}"
    top = "n/a" if s["picks_are_top_rate"] is None else f"{s['picks_are_top_rate']:.1%}"
    return "\n".join(
        [
            f"Fields: {s['fields']}",
            f"Valid RacePreview: {s['valid_rate']:.1%}  (repaired once: {s['repair_rate']:.1%})",
            f"Fallbacks by reason: {s['fallback_reasons'] or 'none'}",
            f"Tool-call error rate: {s['tool_error_rate']:.1%}",
            f"Mean steps: {s['mean_steps']:.2f}",
            f"Latency p50 / p95: {s['latency_p50']:.1f} s / {s['latency_p95']:.1f} s",
            f"Mean tokens in / out: {s['mean_input_tokens']:,.0f} / {s['mean_output_tokens']:,.0f}",
            f"Cited values matching tool data (checkable fields only): {match}",
            f"Valid previews whose picks are exactly the model's top N: {top}",
        ]
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run (or resume) the eval")
    run.add_argument("--fields", type=int, default=30)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--model", default="qwen3.5:9b")
    run.add_argument("--timeout", type=float, default=300.0)
    run.add_argument("--num-ctx", type=int, default=16384)
    run.add_argument("--num-predict", type=int, default=1024)
    run.add_argument("--out", default="results/phase2.jsonl")
    report = sub.add_parser("report", help="summarize saved rows")
    report.add_argument("--out", default="results/phase2.jsonl")
    args = parser.parse_args(argv)

    if args.command == "run":
        client = ResilientClient(
            OllamaClient(args.model, timeout=args.timeout, num_ctx=args.num_ctx, num_predict=args.num_predict)
        )
        run_all(client, sample_fields(args.fields, args.seed), Path(args.out))
        print("Done. Run the 'report' command for the summary.")
        return 0
    rows = _rows(Path(args.out))
    if not rows:
        print("No rows found.")
        return 1
    print(format_report(summarize(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
