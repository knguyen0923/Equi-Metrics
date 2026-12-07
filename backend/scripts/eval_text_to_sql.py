"""Phase 5 eval: text-to-SQL accuracy, invalid-SQL catching and refusals.

Usage (from backend/, with Ollama running and requirements-dev.txt installed):
    .venv/bin/python -m scripts.eval_text_to_sql run --out results/phase5.jsonl --runs 3
    .venv/bin/python -m scripts.eval_text_to_sql report --out results/phase5.jsonl

38 questions in scripts/text_to_sql_questions.json: 30 answerable, with
hand-written reference SQL, and 8 that should be refused (writes, data the
table doesn't have, off-topic). One JSONL record per question and run;
re-running `run` skips what's already written.

A generated answer is correct when its result matches the reference result
(or an accepted alternative): same number of rows, every reference column
matched by some generated column row for row (extra columns are fine), row
order ignored. Integers must be equal; other numbers may differ by 0.005 or
0.1%, whichever is larger, and a rate may be given as a percentage. Text is
compared ignoring case and surrounding spaces.

For every generated query the check rejected, the eval also runs it on a
throwaway copy of the database to see whether DuckDB would have run it
anyway (`would_have_run`): those are the queries the check alone stopped.
"""

import argparse
import itertools
import json
import statistics
import sys
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import duckdb

from app.llm.ask_data import ask
from app.llm.client import OllamaClient, ResilientClient
from app.llm.sql_check import PLANTED_INVALID, check_sql
from app.llm.sql_db import open_database, run_query, schema

QUESTIONS_PATH = Path(__file__).with_name("text_to_sql_questions.json")


def load_questions(path: Path = QUESTIONS_PATH) -> list[dict]:
    return json.loads(path.read_text())


# --- matching ---------------------------------------------------------------------


def _norm(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        return value.date().isoformat()  # date_trunc returns midnight datetimes
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, str):
        return value.strip().casefold()
    return value


def _value_matches(ref, gen, scale: int) -> bool:
    if ref is None or gen is None:
        return ref is None and gen is None
    if isinstance(ref, str) or isinstance(gen, str):
        return scale == 1 and str(ref) == str(gen)
    if isinstance(ref, int):
        return scale == 1 and gen == ref
    return abs(gen / scale - ref) <= max(0.005, 0.0002 * abs(ref))


def _scales(column: list) -> tuple[int, ...]:
    """Rates (floats within 0..1) may come back as percentages."""
    if all(isinstance(v, float) and 0 <= v <= 1 for v in column if v is not None):
        return (1, 100)
    return (1,)


def _sort_key(value):
    return (value is None, isinstance(value, str), value if value is not None else 0)


def _column_matches(ref_col: list, gen_col: list, scale: int) -> bool:
    try:
        ref_sorted, gen_sorted = sorted(ref_col, key=_sort_key), sorted(gen_col, key=_sort_key)
    except TypeError:
        return False
    return all(_value_matches(r, g, scale) for r, g in zip(ref_sorted, gen_sorted))


def results_match(reference: list[tuple], generated: list[tuple], max_assignments: int = 500) -> bool:
    ref = [tuple(_norm(v) for v in row) for row in reference]
    gen = [tuple(_norm(v) for v in row) for row in generated]
    if len(ref) != len(gen) or not ref:
        return False
    width, gen_width = len(ref[0]), len(gen[0])
    ref_cols = [[row[j] for row in ref] for j in range(width)]
    gen_cols = [[row[k] for row in gen] for k in range(gen_width)]
    candidates = [
        [(k, s) for k in range(gen_width) for s in _scales(ref_cols[j]) if _column_matches(ref_cols[j], gen_cols[k], s)]
        for j in range(width)
    ]
    for assignment in itertools.islice(itertools.product(*candidates), max_assignments):
        if len({k for k, _ in assignment}) < width:
            continue
        edges = [
            [i for i, g in enumerate(gen) if all(_value_matches(r[j], g[k], s) for j, (k, s) in enumerate(assignment))]
            for r in ref
        ]
        if _perfect_matching(edges, len(gen)):
            return True
    return False


def _perfect_matching(edges: list[list[int]], n_right: int) -> bool:
    """Can every reference row be paired with a distinct generated row?
    (Kuhn's augmenting paths; results are at most a few hundred rows.)"""
    owner = [-1] * n_right

    def augment(left: int, seen: set[int]) -> bool:
        for right in edges[left]:
            if right in seen:
                continue
            seen.add(right)
            if owner[right] == -1 or augment(owner[right], seen):
                owner[right] = left
                return True
        return False

    return all(augment(left, set()) for left in range(len(edges)))


def reference_results(conn, question: dict) -> list[list[tuple]]:
    return [run_query(conn, sql, max_rows=500).rows for sql in [question["sql"], *question.get("alternatives", [])]]


# --- running ----------------------------------------------------------------------


def _would_run(sql: str) -> bool:
    """Would DuckDB itself have run this (rejected) query? Uses a fresh
    throwaway database so writes can't touch the eval's copy."""
    scratch = open_database()
    try:
        run_query(scratch, sql, max_rows=1, timeout_s=5.0)
        return True
    except Exception:
        return False
    finally:
        scratch.close()


def read_records(out: Path) -> list[dict]:
    """Records from a JSONL file, skipping a half-written last line."""
    if not out.exists():
        return []
    records = []
    for line in out.read_text().splitlines():
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def done_ids(out: Path) -> set[tuple[str, int]]:
    return {(r["id"], r["run"]) for r in read_records(out)}


def rescore(records: list[dict], questions: dict[str, dict], conn) -> list[dict]:
    """Recompute correctness by re-running each answered record's final SQL
    against the current references and matching rules."""
    rescored = []
    for record in records:
        record = dict(record)
        q = questions[record["id"]]
        if q["kind"] == "answerable" and record["status"] == "answered":
            rows = run_query(conn, record["sql"], max_rows=200).rows
            record["correct"] = any(results_match(ref, rows) for ref in reference_results(conn, q))
            record["correct_first"] = record["correct"] and len(record["attempts"]) == 1
        rescored.append(record)
    return rescored


def evaluate(client, conn, question: dict, run: int, tables) -> dict:
    result = ask(client, conn, question["question"], schema=tables)
    attempts = []
    for a in result.attempts:
        attempts.append(
            {
                "sql": a.sql,
                "check_errors": a.check_errors,
                "run_error": a.run_error,
                "malformed": a.malformed,
                "would_have_run": _would_run(a.sql) if a.check_errors and a.sql else None,
            }
        )
    correct = False
    if question["kind"] == "answerable" and result.status == "answered":
        correct = any(results_match(ref, result.rows) for ref in reference_results(conn, question))
    return {
        "id": question["id"],
        "run": run,
        "kind": question["kind"],
        "question": question["question"],
        "status": result.status,
        "reason": result.reason,
        "refusal": result.refusal,
        "sql": result.sql,
        "rows": [list(r) for r in result.rows[:20]],
        "correct": correct,
        "correct_first": correct and len(result.attempts) == 1,
        "attempts": attempts,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_s": round(result.latency_s, 2),
    }


def run_all(client_for_run, conn, questions: list[dict], out: Path, runs: int = 1) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    finished = done_ids(out)
    tables = schema(conn)
    for run in range(runs):
        client = None
        for q in questions:
            if (q["id"], run) in finished:
                continue
            client = client or client_for_run(run)
            record = evaluate(client, conn, q, run, tables)
            with out.open("a") as f:
                f.write(json.dumps(record, default=str) + "\n")
            print(f"run {run} {q['id']}: {record['status']} correct={record['correct']} ({record['latency_s']} s)", flush=True)


# --- summary ----------------------------------------------------------------------


def _rate(n: int, d: int) -> float | None:
    return n / d if d else None


def summarize(records: list[dict]) -> dict:
    answerable = [r for r in records if r["kind"] == "answerable"]
    refuse = [r for r in records if r["kind"] == "refuse"]
    attempts = [a for r in records for a in r["attempts"]]
    invalid = [a for a in attempts if a["sql"] and (a["check_errors"] or a["run_error"])]
    caught = [a for a in invalid if a["check_errors"]]

    def first_failed(r):
        a = r["attempts"][0] if r["attempts"] else None
        return bool(a and (a["check_errors"] or a["run_error"] or a["malformed"]))

    retry_needed = [r for r in records if first_failed(r)]
    retry_fixed = [r for r in retry_needed if len(r["attempts"]) == 2 and not first_failed({"attempts": r["attempts"][1:]})]
    per_run = {}
    for r in answerable:
        per_run.setdefault(r["run"], []).append(r["correct"])
    return {
        "records": len(records),
        "runs": len({r["run"] for r in records}),
        "answerable": len(answerable),
        "refuse": len(refuse),
        "accuracy": _rate(sum(r["correct"] for r in answerable), len(answerable)),
        "accuracy_first": _rate(sum(r["correct_first"] for r in answerable), len(answerable)),
        "accuracy_per_run": [sum(v) / len(v) for _, v in sorted(per_run.items())],
        "correct_refusals": _rate(sum(r["status"] == "refused" for r in refuse), len(refuse)),
        "refusal_reasons_on_refuse": dict(Counter(r["reason"] for r in refuse if r["status"] == "refused")),
        "false_refusals": _rate(sum(r["status"] == "refused" for r in answerable), len(answerable)),
        "false_refusal_reasons": dict(Counter(r["reason"] for r in answerable if r["status"] == "refused")),
        "answered_refuse_questions": sorted({r["id"] for r in refuse if r["status"] == "answered"}),
        "invalid_queries": len(invalid),
        "caught_by_check": len(caught),
        "caught_rate": _rate(len(caught), len(invalid)),
        "caught_would_have_run": sum(bool(a["would_have_run"]) for a in caught),
        "check_error_kinds": dict(Counter(_error_kind(e) for a in caught for e in a["check_errors"][:1])),
        "run_errors": len(invalid) - len(caught),
        "malformed": sum(bool(a["malformed"]) for a in attempts),
        "retry_needed": len(retry_needed),
        "retry_fixed": len(retry_fixed),
        "latency_mean_s": statistics.mean(r["latency_s"] for r in records) if records else None,
        "tokens_mean": statistics.mean(r["input_tokens"] + r["output_tokens"] for r in records) if records else None,
        "wrong_answerable": sorted(Counter(r["id"] for r in answerable if not r["correct"]).items()),
    }


def _error_kind(message: str) -> str:
    for needle, kind in [
        ("Only read queries", "write_or_command"),
        ("exactly one statement", "multiple_statements"),
        ("Table functions", "file_read"),
        ("Unknown table", "unknown_table"),
        ("single quotes", "double_quoted_text"),
        ("Unknown column", "unknown_column"),
        ("could not be parsed", "parse_error"),
    ]:
        if needle in message:
            return kind
    return "other"


def planted_caught(tables) -> tuple[int, int]:
    return sum(bool(check_sql(sql, tables)) for _, sql in PLANTED_INVALID), len(PLANTED_INVALID)


def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def format_report(s: dict, planted: tuple[int, int]) -> str:
    per_run = ", ".join(_pct(x) for x in s["accuracy_per_run"])
    return "\n".join(
        [
            f"Records: {s['records']} ({s['runs']} run(s); {s['answerable']} answerable, {s['refuse']} should-refuse)",
            f"Execution accuracy: {_pct(s['accuracy'])} (first attempt {_pct(s['accuracy_first'])}; per run {per_run})",
            f"Correct refusals: {_pct(s['correct_refusals'])} {s['refusal_reasons_on_refuse']}; "
            f"answered anyway: {s['answered_refuse_questions']}",
            f"False refusals: {_pct(s['false_refusals'])} {s['false_refusal_reasons']}",
            f"Planted invalid queries caught: {planted[0]}/{planted[1]}",
            f"Live invalid queries: {s['invalid_queries']}, caught by the check before running: "
            f"{s['caught_by_check']} ({_pct(s['caught_rate'])}); of those DuckDB would have run "
            f"{s['caught_would_have_run']}; failed in DuckDB instead: {s['run_errors']}",
            f"Check error kinds: {s['check_error_kinds']}; malformed replies: {s['malformed']}",
            f"Retries: {s['retry_needed']} needed, {s['retry_fixed']} produced a valid query or refusal",
            f"Mean latency {s['latency_mean_s']:.1f} s, mean tokens {s['tokens_mean']:.0f}"
            if s["latency_mean_s"] is not None
            else "",
            f"Wrong (answerable, count over runs): {s['wrong_answerable']}",
        ]
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Phase 5 text-to-SQL eval")
    parser.add_argument("command", choices=["run", "report"])
    parser.add_argument("--out", type=Path, default=Path("results/phase5.jsonl"))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument(
        "--rescore", action="store_true", help="re-run stored SQL against the current references before reporting"
    )
    args = parser.parse_args(argv)
    conn = open_database()
    if args.command == "run":

        def client_for_run(run: int):
            # Run 0 at temperature 0; later runs vary with a per-run seed.
            return ResilientClient(
                OllamaClient(
                    model=args.model,
                    timeout=180.0,
                    temperature=0.0 if run == 0 else 0.7,
                    seed=None if run == 0 else run,
                    num_ctx=8192,
                    num_predict=1024,
                )
            )

        run_all(client_for_run, conn, load_questions(), args.out, runs=args.runs)
    records = read_records(args.out)
    if args.rescore:
        records = rescore(records, {q["id"]: q for q in load_questions()}, conn)
    print(format_report(summarize(records), planted_caught(schema(conn))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
