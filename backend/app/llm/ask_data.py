"""Phase 5: answer questions about the race data by writing SQL.

One complete() call asks the LLM for JSON: {"sql": "..."} or
{"refuse": "reason"}. The SQL goes through app/llm/sql_check.py and, if it
passes, runs against the in-memory DuckDB from app/llm/sql_db.py. A
malformed reply, a failed check or a database error is sent back once with
the problem; if the second attempt fails too, the result is a refusal with
reason "invalid". LLM errors propagate to the caller.
"""

import json
import time
from dataclasses import dataclass, field

import duckdb

from app.llm.client import LLMClient
from app.llm.ranking import _extract_json_object
from app.llm.sql_check import check_sql
from app.llm.sql_db import TEST_RACES_CSV, run_query, schema as read_schema

# One line per column of test_races.csv; the prompt pairs these with the
# types DuckDB reports.
COLUMN_NOTES = {
    "runner_horse": "horse name, with country suffix, e.g. 'Coton Star (FR)'",
    "race_region": "country code of the course, e.g. 'GB', 'IRE', 'FR'",
    "race_course": "course name, e.g. 'Ascot'",
    "race_class": "'Class 1' (best) to 'Class 6'; '0' means unclassed (most non-GB races)",
    "race_going": "ground condition",
    "race_surface": "'Turf', 'AW' (all-weather) or 'Dirt'",
    "runner_age": "age in years",
    "runner_sex": "G gelding, F filly, C colt, M mare, H horse, R rig",
    "runner_weight_lbs": "weight carried, lbs",
    "runner_draw": "starting stall; 0 when unknown",
    "runner_headgear": "headgear code; '0' means none",
    "runner_or": "official rating before the race; -1 when missing",
    "runner_rpr": "Racing Post Rating earned in this race (post-race); -1 when missing",
    "runner_tsr": "Topspeed rating earned in this race (post-race); -1 when missing",
    "runner_sp_dec": "starting price as decimal odds (lower = more fancied); 0 when missing",
    "runner_bsp": "Betfair starting price, decimal; 0 when missing",
    "runner_jockey": "jockey name",
    "runner_trainer": "trainer name",
    "runner_position": "finishing position (1 = won)",
    "race_dist_meters": "race distance in metres",
    "distance_category": "'Sprint', 'Mile', 'Medium' or 'Long'",
    "winner": "1 if the runner won, else 0",
    "race_race_id": "source race id (use race_key to count races)",
    "sire_win_rate": "win rate of the sire's offspring (0-1)",
    "sire_avg_rpr": "average RPR of the sire's offspring",
    "sire_avg_tsr": "average TSR of the sire's offspring",
    "sire_sample_size": "number of runs behind the sire stats",
    "damsire_win_rate": "win rate of the damsire's offspring's offspring (0-1)",
    "damsire_avg_rpr": "average RPR for the damsire",
    "damsire_avg_tsr": "average TSR for the damsire",
    "damsire_sample_size": "number of runs behind the damsire stats",
    "dam_win_rate": "win rate of the dam's offspring (0-1)",
    "dam_avg_rpr": "average RPR of the dam's offspring",
    "dam_avg_tsr": "average TSR of the dam's offspring",
    "dam_sample_size": "number of runs behind the dam stats",
    "pedigree_score": "combined pedigree score",
    "race_date": "race date (2026-03-21 to 2026-05-26)",
    "horse_elo_before": "horse's Elo rating going into the race",
    "horse_elo_rank": "rank of the horse's Elo within its race (1 = highest; tied horses share a rank)",
    "horse_elo_vs_race_avg": "horse's Elo minus the race's average Elo",
    "elo_bucket": "Elo band, e.g. '(1500, 1600]'",
    "pedigree_quartile": "'Q1' to 'Q4'",
    "or_rank": "rank of official rating within the race",
    "rpr_rank": "rank of RPR within the race",
    "tsr_rank": "rank of TSR within the race",
    "elo_rank": "rank of Elo within the race, ties averaged",
    "rpr_missing": "1 if RPR is missing",
    "tsr_missing": "1 if TSR is missing",
    "or_missing": "1 if official rating is missing",
    "race_key": "the race identifier used throughout this project (what 'a race' means here)",
}

_VALUES = {
    "race_class": ["Class 1", "Class 2", "Class 3", "Class 4", "Class 5", "Class 6", "0"],
    "race_surface": ["Turf", "AW", "Dirt"],
    "distance_category": ["Sprint", "Mile", "Medium", "Long"],
    "race_going": [
        "Good", "Standard", "Good To Firm", "Good To Soft", "Soft", "Good To Yielding",
        "Standard To Slow", "Firm", "Very Soft", "Fast", "Yielding", "Soft To Heavy",
        "Yielding To Soft", "Heavy", "Muddy",
    ],
    "race_region": ["GB", "IRE", "FR", "HK", "AUS", "USA", "JPN", "UAE", "..."],
}


def _build_prompt() -> str:
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE runners AS SELECT * FROM read_csv_auto(?) LIMIT 0", [str(TEST_RACES_CSV)])
    types = read_schema(conn)["runners"]
    conn.close()
    columns = "\n".join(f"- {name} {dtype}: {COLUMN_NOTES.get(name, '')}" for name, dtype in types.items())
    values = "\n".join(f"- {name}: {', '.join(repr(v) for v in vals)}" for name, vals in _VALUES.items())
    return f"""You answer questions about horse races by writing one DuckDB SQL query.

There is one table, runners: one row per horse per race, 16,016 runners in 1,770 races (GB, Ireland, France and other countries, 21 March to 26 May 2026).

Columns:
{columns}

Values:
{values}

Conventions:
- A race is one race_key: count races with COUNT(DISTINCT race_key), never COUNT(*), which counts runners. "Wins" = SUM(winner); "runs" or "rides" = COUNT(*); win rate = AVG(winner) or SUM(winner) / COUNT(*).
- Text values use single quotes and match exactly, e.g. race_surface = 'Turf'.
- For "most" or "best" questions, order by the measure and LIMIT the result; when ranking win rates, require a sensible minimum number of runs only if the question asks for it.
- Use only the columns above. Only SELECT queries are allowed.
- If the question needs information that no column holds, refuse. Don't answer with a different column as a stand-in.

Reply with JSON only, no prose:
{{"sql": "<one SELECT query>"}}
or, if the question asks to change data, needs information the table doesn't have, or isn't about this data:
{{"refuse": "<one sentence why>"}}"""


SYSTEM_PROMPT = _build_prompt()


@dataclass
class Attempt:
    sql: str | None = None
    check_errors: list[str] = field(default_factory=list)
    run_error: str | None = None
    malformed: str | None = None

    @property
    def failed(self) -> bool:
        return bool(self.check_errors or self.run_error or self.malformed)


@dataclass
class AskResult:
    status: str  # "answered" | "refused"
    reason: str | None = None  # None | "model" | "invalid"
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    refusal: str | None = None
    attempts: list[Attempt] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0


def _parse_reply(text: str) -> tuple[str | None, str | None]:
    """(sql, refusal); raises ValueError on anything else."""
    try:
        data = json.loads(_extract_json_object(text))
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"The reply wasn't a JSON object ({exc}).") from exc
    sql, refusal = data.get("sql"), data.get("refuse")
    if (sql is None) == (refusal is None) or not isinstance(sql or refusal, str):
        raise ValueError('Reply with exactly one key: "sql" (a string) or "refuse" (a string).')
    return sql, refusal


def _retry_prompt(question: str, attempt: Attempt) -> str:
    problems = attempt.check_errors or [attempt.run_error or attempt.malformed]
    previous = f"Your query:\n{attempt.sql}\n\n" if attempt.sql else ""
    listed = "\n".join(f"- {p}" for p in problems)
    return (
        f"Question: {question}\n\n{previous}It was rejected:\n{listed}\n\n"
        "Fix it and reply with JSON only, or refuse if the table can't answer the question."
    )


def ask(client: LLMClient, conn: duckdb.DuckDBPyConnection, question: str, schema=None) -> AskResult:
    tables = schema or read_schema(conn)
    result = AskResult(status="refused")
    started = time.perf_counter()
    prompt = f"Question: {question}"
    for _ in range(2):
        response = client.complete(SYSTEM_PROMPT, prompt)
        result.input_tokens += response.input_tokens
        result.output_tokens += response.output_tokens
        attempt = Attempt()
        result.attempts.append(attempt)
        try:
            sql, refusal = _parse_reply(response.text)
        except ValueError as exc:
            attempt.malformed = str(exc)
        else:
            if refusal is not None:
                result.reason, result.refusal = "model", refusal
                break
            attempt.sql = sql.strip()
            attempt.check_errors = check_sql(attempt.sql, tables)
            if not attempt.check_errors:
                try:
                    query = run_query(conn, attempt.sql)
                except Exception as exc:  # duckdb.Error, QueryTimeout, or e.g. OverflowError while fetching
                    attempt.run_error = (str(exc).splitlines() or [type(exc).__name__])[0]
                else:
                    result.status, result.sql = "answered", attempt.sql
                    result.columns, result.rows, result.truncated = query.columns, query.rows, query.truncated
                    break
        prompt = _retry_prompt(question, attempt)
    else:
        result.reason = "invalid"
        result.refusal = "I couldn't write a valid query for that question."
    result.latency_s = time.perf_counter() - started
    return result
