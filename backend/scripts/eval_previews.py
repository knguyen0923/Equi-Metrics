"""Phase 3 eval: how many preview claims fail fact-checking, and what is left
after validation, on seeded custom fields with a mix of questions.

Usage (from backend/, with Ollama running):
    .venv/bin/python -m scripts.eval_previews run --out results/phase3.jsonl
    .venv/bin/python -m scripts.eval_previews report --out results/phase3.jsonl

"Before" is the agent's first validated answer; "after" is what it returns
(verified, partial with failing claims dropped, or fallback with no text).
The validator's own "after" rate is 0% by construction, so the write-up
pairs it with a hand audit of returned claims (see TAKEAWAYS.md).
Fields come from Phase 2's sample_fields; resuming works the same way.
"""

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

from app.llm.agent import DEFAULT_QUESTION, run_agent
from app.llm.client import OllamaClient, ResilientClient
from app.llm.tools import execute
from scripts.eval_race_agent import _UNAVAILABLE, _nearest_rank, _rows, done_ids, sample_fields


def question_for(index: int, ranking: list[dict]) -> tuple[str, str]:
    """(kind, question) rotating through four templates."""
    top, second = ranking[0]["horse"], ranking[1]["horse"]
    templates = [
        ("preview", DEFAULT_QUESTION),
        ("jockey_trainer", "How do the jockeys and trainers of the model's top picks compare? Use their records."),
        ("profile", f"What in {top}'s profile supports the model's view of it?"),
        ("why_above", f"Why does the model rank {top} above {second}?"),
    ]
    return templates[index % len(templates)]


_ERROR_KINDS = [
    # Messages quoting the claim come first, so words inside the quote can't mislabel them.
    ("makes a comparison;", "undeclared_comparison"),
    ("but the comparison", "comparison_wording"),
    ("not the highest", "false_comparison"),
    ("not the lowest", "false_comparison"),
    (" is rank ", "false_comparison"),
    ("already a ranking", "bad_comparison"),
    ("not numeric", "bad_comparison"),
    ("value to compare", "bad_comparison"),
    ("not in this field", "invented_horse"),
    ("picked twice", "duplicate_pick"),
    ("has model_rank", "wrong_rank"),
    ("post-race", "forbidden_field"),
    ("not a citable field", "unknown_field"),
    ("in the data, not", "wrong_value"),
    ("data for", "wrong_value"),
]


def classify_error(message: str) -> str:
    for fragment, kind in _ERROR_KINDS:
        if fragment in message:
            return kind
    return "other"


def _row(index: int, field_id: str, kind: str, question: str, result) -> dict:
    first, final = result.first_report, result.final_report
    rejections = Counter(classify_error(c.errors[0]) for c in first.checks if not c.ok) if first else Counter()
    comparisons = (
        sum(1 for p in result.first_preview.picks for r in p.reasons if r.comparison is not None)
        if result.first_preview
        else 0
    )
    return {
        "field_id": field_id,
        "question_kind": kind,
        "question": question,
        "status": result.status,
        "fallback_reason": result.fallback_reason,
        "steps": result.steps,
        "repaired": result.repaired,
        "validation_retried": result.validation_retried,
        "first_ok": None if first is None else first.ok,
        "before_claims": first.total_claims if first else 0,
        "before_unsupported": first.unsupported_claims if first else 0,
        "after_claims": final.total_claims if final else 0,
        "after_unsupported": final.unsupported_claims if final else 0,
        "rejections": dict(rejections),
        "first_errors": list(first.errors) if first else [],
        "comparisons_declared": comparisons,
        "tools_used": [c["name"] for c in result.tool_calls],
        "tool_errors": sum(1 for c in result.tool_calls if not c["ok"]),
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_s": round(result.latency_s, 2),
        "first_preview": result.first_preview.model_dump() if result.first_preview else None,
        "preview": result.preview.model_dump() if result.preview else None,
    }


def run_all(client, fields, out_path: Path, log=print, max_unavailable: int = 3) -> None:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    finished = done_ids(out_path)
    streak = 0
    with out_path.open("a") as handle:
        for index, (field_id, context, profile_ids) in enumerate(fields):
            if field_id in finished:
                continue
            ranking = execute("predict_field", {"context": context, "profile_ids": profile_ids})["ranking"]
            kind, question = question_for(index, ranking)
            result = run_agent(client, context, profile_ids, question=question)
            row = _row(index, field_id, kind, question, result)
            handle.write(json.dumps(row) + "\n")
            handle.flush()
            log(
                f"{field_id} [{kind}]: {row['status']} claims {row['before_unsupported']}/{row['before_claims']} "
                f"rejected, {row['after_claims']} shown, steps={row['steps']} {row['latency_s']}s"
            )
            streak = streak + 1 if str(row["fallback_reason"] or "").startswith(_UNAVAILABLE) else 0
            if streak >= max_unavailable:
                log("LLM unreachable for several fields in a row; stopping. Re-run to resume.")
                return


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    generated = sum(r["before_claims"] for r in rows)
    rejected = sum(r["before_unsupported"] for r in rows)
    shown = sum(r["after_claims"] for r in rows)
    retried = [r for r in rows if r.get("validation_retried")]
    rejections: Counter = Counter()
    tools: Counter = Counter()
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        rejections.update(r["rejections"])
        tools.update(r["tools_used"])
        by_kind[r["question_kind"]].append(r)
    statuses = Counter(r["status"] for r in rows)
    return {
        "fields": n,
        "claims_generated": generated,
        "claims_rejected": rejected,
        "claims_shown": shown,
        "unsupported_before": rejected / generated if generated else None,
        "unsupported_after": sum(r["after_unsupported"] for r in rows) / shown if shown else None,
        "status_rates": {s: statuses[s] / n for s in ("verified", "partial", "fallback") if statuses[s]},
        "retry_success_rate": sum(1 for r in retried if r["status"] == "verified") / len(retried) if retried else None,
        "rejections": dict(rejections),
        "comparisons_declared": sum(r["comparisons_declared"] for r in rows),
        "tool_counts": dict(tools),
        "by_question": {
            kind: {
                "fields": len(group),
                "verified_rate": sum(1 for r in group if r["status"] == "verified") / len(group),
                "unsupported_before": (
                    sum(r["before_unsupported"] for r in group) / sum(r["before_claims"] for r in group)
                    if sum(r["before_claims"] for r in group)
                    else None
                ),
            }
            for kind, group in by_kind.items()
        },
        "mean_steps": statistics.mean(r["steps"] for r in rows),
        "latency_p50": _nearest_rank([r["latency_s"] for r in rows], 0.5),
        "latency_p95": _nearest_rank([r["latency_s"] for r in rows], 0.95),
    }


def _pct(value) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def format_report(s: dict) -> str:
    lines = [
        f"Fields: {s['fields']}",
        f"Claims generated (first answers): {s['claims_generated']}",
        f"Claims rejected: {s['claims_rejected']}",
        f"Unsupported-claim rate before validation: {_pct(s['unsupported_before'])}",
        f"Unsupported-claim rate after validation (validator's own view): {_pct(s['unsupported_after'])}",
        f"Claims shown: {s['claims_shown']}",
        "Outcomes: " + ", ".join(f"{k} {v:.1%}" for k, v in s["status_rates"].items()),
        f"Retry success rate: {_pct(s['retry_success_rate'])}",
        f"Rejections by check: {s['rejections'] or 'none'}",
        f"Comparisons declared (first answers): {s['comparisons_declared']}",
        f"Tool calls: {s['tool_counts']}",
        f"Mean steps: {s['mean_steps']:.2f}; latency p50 / p95: {s['latency_p50']:.1f} s / {s['latency_p95']:.1f} s",
        "By question:",
    ]
    for kind, q in s["by_question"].items():
        lines.append(
            f"  {kind:<15} fields {q['fields']:>2}  verified {q['verified_rate']:.0%}  "
            f"unsupported before {_pct(q['unsupported_before'])}"
        )
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run (or resume) the eval")
    run.add_argument("--fields", type=int, default=50)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--model", default="qwen3.5:9b")
    run.add_argument("--timeout", type=float, default=300.0)
    run.add_argument("--num-ctx", type=int, default=16384)
    run.add_argument("--num-predict", type=int, default=1536)
    run.add_argument("--out", default="results/phase3.jsonl")
    report = sub.add_parser("report", help="summarize saved rows")
    report.add_argument("--out", default="results/phase3.jsonl")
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
