"""Benchmark an LLM ranking horses from race cards against XGBRanker.

Usage (from backend/):
    .venv/bin/python -m scripts.eval_llm_ranker run --out results/phase1.jsonl
    .venv/bin/python -m scripts.eval_llm_ranker report --out results/phase1.jsonl

`run` is resumable: every (config, run, race) result is appended to the
JSONL file as soon as it finishes, and finished keys are skipped on the next
start, so it can be interrupted (Ctrl-C, sleep, Ollama restart) and resumed.

Fairness note: runner_rpr / runner_tsr look like post-race ratings, so they
are never shown to the LLM and XGBRanker's as-is number is labeled in the
report as not a fair opponent. See TAKEAWAYS.md.
"""

import json
import statistics
from pathlib import Path

import pandas as pd

CONFIGS = ("zero_shot", "few_shot", "anonymized")


def pick_example_races(races, n: int = 3):
    """First n races (by key order) with at least 5 runners, used as few-shot
    examples and held out of the sampling pool."""
    return [(key, df) for key, df in races if len(df) >= 5][:n]


def sample_races(races, example_keys: set, n: int, seed: int):
    pool = [(key, df) for key, df in races if key not in example_keys]
    if n >= len(pool):
        return pool
    keep = sorted(pd.Series(range(len(pool))).sample(n=n, random_state=seed).tolist())
    return [pool[i] for i in keep]


def true_order(race_df: pd.DataFrame) -> list[str]:
    position = pd.to_numeric(race_df["runner_position"], errors="coerce")
    ordered = race_df.assign(_pos=position).sort_values("_pos", na_position="last", kind="stable")
    return ordered["runner_horse"].tolist()


def done_keys(path: Path) -> set[tuple[str, int, str]]:
    path = Path(path)
    if not path.exists():
        return set()
    keys = set()
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            keys.add((row["config"], row["run"], row["race_key"]))
    return keys


def aggregate(rows: list[dict], configs) -> dict:
    out = {}
    for config in configs:
        mine = [r for r in rows if r["config"] == config]
        if not mine:
            continue
        by_run: dict[int, list[dict]] = {}
        for r in mine:
            by_run.setdefault(r["run"], []).append(r)
        runs = [
            {
                "top1": sum(r["top1"] for r in by_run[run]) / len(by_run[run]),
                "ndcg3": sum(r["ndcg3"] for r in by_run[run]) / len(by_run[run]),
            }
            for run in sorted(by_run)
        ]
        top1s = [r["top1"] for r in runs]
        ndcgs = [r["ndcg3"] for r in runs]
        out[config] = {
            "runs": runs,
            "top1_mean": statistics.fmean(top1s),
            "top1_std": statistics.pstdev(top1s),
            "ndcg3_mean": statistics.fmean(ndcgs),
            "ndcg3_std": statistics.pstdev(ndcgs),
            "invalid_rate": sum(not r["valid"] for r in mine) / len(mine),
            "retry_rate": sum(r["retried"] for r in mine) / len(mine),
            "latency_mean": statistics.fmean(r["latency_s"] for r in mine),
            "tokens_in": sum(r["input_tokens"] for r in mine),
            "tokens_out": sum(r["output_tokens"] for r in mine),
        }
    return out
