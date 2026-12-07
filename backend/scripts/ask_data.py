"""Ask the race data a question in plain English (Phase 5, offline).

Usage (from backend/, with Ollama running and duckdb/sqlglot installed from
requirements-dev.txt):
    .venv/bin/python -m scripts.ask_data "which trainers win most in Class 1 turf sprints?"

Prints the generated SQL and up to 20 result rows, or why it refused. Uses
the LLM backend from settings (local Ollama by default).
"""

import argparse
import sys

from app.config import settings
from app.llm.ask_data import ask
from app.llm.client import build_client
from app.llm.sql_db import open_database


def format_result(result, max_rows: int = 20) -> str:
    if result.status == "refused":
        lines = [f"Refused: {result.refusal}"]
        if result.attempts and result.attempts[-1].sql:
            lines.append(f"Last attempt: {result.attempts[-1].sql}")
        return "\n".join(lines)
    lines = [result.sql, "", " | ".join(result.columns)]
    for row in result.rows[:max_rows]:
        lines.append(" | ".join(f"{v:.3f}" if isinstance(v, float) else str(v) for v in row))
    shown = min(len(result.rows), max_rows)
    if len(result.rows) > max_rows or result.truncated:
        lines.append(f"... showing {shown} rows")
    lines.append(f"\n({result.latency_s:.1f} s, {len(result.attempts)} attempt(s))")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    args = parser.parse_args(argv)
    result = ask(build_client(settings), open_database(), args.question)
    print(format_result(result))
    return 0 if result.status == "answered" else 1


if __name__ == "__main__":
    sys.exit(main())
