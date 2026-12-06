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

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import pandas as pd

from app.llm.client import CircuitOpenError, OllamaClient, ResilientClient, TransientLLMError
from app.llm.race_card import build_race_card
from app.llm.ranking import (
    SYSTEM_PROMPT,
    RankResult,
    few_shot_prompt,
    rank_race,
    zero_shot_prompt,
)
from scripts.ranking_metrics import evaluate, ndcg_at_k, rank_by_column, single_winner_races

DATA_PATH = Path(__file__).resolve().parent.parent / "app" / "ml" / "data" / "test_races.csv"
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


def _is_transient_failure(row: dict) -> bool:
    return str(row.get("error") or "").startswith("transient:")


def done_keys(path: Path) -> set[tuple[str, int, str]]:
    """Keys that are finished. Rows that failed only because the backend was
    unreachable or timed out are not finished: resume retries them."""
    path = Path(path)
    if not path.exists():
        return set()
    keys = set()
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            if not _is_transient_failure(row):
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


def build_examples(example_races) -> list[tuple[str, list[str]]]:
    examples = []
    for _, df in example_races:
        card = build_race_card(df, strip_country_suffix=True)
        label_for = {name: label for label, name in card.label_to_name.items()}
        examples.append((card.text, [label_for[name] for name in true_order(df)]))
    return examples


def run_config_race(client, config: str, run: int, race_key: str, race_df: pd.DataFrame, examples) -> dict:
    card = build_race_card(race_df, anonymize=(config == "anonymized"), strip_country_suffix=True)
    if config == "few_shot":
        user = few_shot_prompt(card.text, examples)
    else:
        user = zero_shot_prompt(card.text)
    winner = race_df.loc[race_df["winner"] == 1, "runner_horse"].iloc[0]

    try:
        result = rank_race(client, SYSTEM_PROMPT, user, card.horses)
    except TransientLLMError as exc:  # CircuitOpenError is not Transient: it propagates and stops the run
        result = RankResult(None, False, True, 0, 0, 0.0, f"transient: {exc}")

    if result.valid:
        ranked = [card.label_to_name[label] for label in result.order]
        top1 = float(ranked[0] == winner)
        ndcg3 = ndcg_at_k(ranked, {winner: 1.0}, k=3)
    else:  # invalid output counts as a miss
        top1 = ndcg3 = 0.0
    return {
        "config": config,
        "run": run,
        "race_key": race_key,
        "valid": result.valid,
        "retried": result.retried,
        "error": result.error,
        "top1": top1,
        "ndcg3": ndcg3,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_s": result.latency_s,
    }


def run_all(client_factory, configs, runs: int, sampled, examples, out_path: Path, log=print) -> None:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    finished = done_keys(out_path)
    planned = {(config, run, race_key) for run in range(runs) for config in configs for race_key, _ in sampled}
    total = len(planned)
    written = len(finished & planned)  # rows of other configs/runs in the file don't count toward this run
    started = time.monotonic()
    new_rows = 0
    with out_path.open("a") as handle:
        for run in range(runs):
            client = client_factory(run)
            for config in configs:
                for race_key, race_df in sampled:
                    if (config, run, race_key) in finished:
                        continue
                    row = run_config_race(client, config, run, race_key, race_df, examples)
                    handle.write(json.dumps(row) + "\n")
                    handle.flush()
                    written += 1
                    new_rows += 1
                    if new_rows % 10 == 0:
                        per_row = (time.monotonic() - started) / new_rows
                        remaining = (total - written) * per_row
                        log(f"{written}/{total} rows, ~{remaining / 3600:.1f} h left")


def format_report(agg: dict, baselines, n_races: int) -> str:
    lines = [f"Races: {n_races}. LLM rows scored on the same races as the baselines.", ""]
    lines.append(f"{'Ranking':<44} {'Top-1':>16} {'NDCG@3':>16} {'invalid':>8} {'retry':>7} {'lat s':>6}")
    for label, result in baselines:
        tag = label
        if "as-is" in label:
            tag += " (uses post-race RPR/TSR - not a fair opponent)"
        if "masked" in label:
            tag += " (approximate)"
        lines.append(f"{tag:<44} {result['top1']:>15.1%} {result['ndcg3']:>16.3f}")
    for config, a in agg.items():
        top1 = f"{a['top1_mean']:.1%} +/- {a['top1_std'] * 100:.1f}"
        ndcg = f"{a['ndcg3_mean']:.3f} +/- {a['ndcg3_std']:.3f}"
        lines.append(
            f"LLM {config:<40} {top1:>16} {ndcg:>16} {a['invalid_rate']:>8.1%} {a['retry_rate']:>7.1%} {a['latency_mean']:>6.1f}"
        )
    tokens_in = sum(a["tokens_in"] for a in agg.values())
    tokens_out = sum(a["tokens_out"] for a in agg.values())
    lines += ["", f"Tokens: {tokens_in:,} in / {tokens_out:,} out. Cost: $0 (local Ollama)."]
    return "\n".join(lines)


def _load_rows(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    latest: dict[tuple, dict] = {}  # a retried key replaces its earlier transient-failure row
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            latest[(row["config"], row["run"], row["race_key"])] = row
    return list(latest.values())


def cmd_run(args) -> int:
    df = pd.read_csv(DATA_PATH, low_memory=False)
    races = single_winner_races(df)
    example_races = pick_example_races(races, 3)
    sampled = sample_races(races, {k for k, _ in example_races}, args.races, args.seed)
    print(f"{len(sampled)} races x {args.runs} runs x {len(args.configs)} configs; model {args.model}")
    examples = build_examples(example_races)

    def factory(run: int):
        return ResilientClient(
            OllamaClient(
                args.model,
                timeout=args.timeout,
                temperature=args.temperature,
                seed=run,
                num_ctx=args.num_ctx,
                num_predict=args.num_predict,
            )
        )

    try:
        run_all(factory, args.configs, args.runs, sampled, examples, Path(args.out))
    except CircuitOpenError:
        print("Ollama stopped responding (circuit open). Rows so far are saved; re-run to resume.")
        return 1
    print("Done. Run the 'report' command for the table.")
    return 0


def cmd_report(args) -> int:
    from app.ml import registry  # heavy import (loads the model)
    from scripts.eval_ranker import mask_ratings

    rows = _load_rows(args.out)
    if not rows:
        print("No rows found.")
        return 1
    keys = {r["race_key"] for r in rows}
    df = pd.read_csv(DATA_PATH, low_memory=False)
    races = [(k, g) for k, g in single_winner_races(df) if k in keys]
    baselines = [
        ("Favorite (lowest runner_sp_dec)", evaluate(races, lambda g: rank_by_column(g, "runner_sp_dec", True))),
        ("XGBRanker as-is", evaluate(races, lambda g: [r.horse for r in registry._score_and_rank(g)])),
        (
            "XGBRanker, RPR/TSR masked",
            evaluate(races, lambda g: [r.horse for r in registry._score_and_rank(mask_ratings(g))]),
        ),
    ]
    print(format_report(aggregate(rows, CONFIGS), baselines, n_races=len(races)))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run (or resume) the benchmark")
    run.add_argument("--races", type=int, default=300)
    run.add_argument("--runs", type=int, default=3)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--model", default="qwen3.5:9b")
    run.add_argument("--configs", nargs="+", default=list(CONFIGS), choices=CONFIGS)
    run.add_argument("--temperature", type=float, default=0.7)
    run.add_argument("--timeout", type=float, default=300.0)
    run.add_argument("--num-ctx", type=int, default=16384, help="Ollama context window (default 4096 truncates few-shot)")
    run.add_argument("--num-predict", type=int, default=512, help="max tokens generated per reply")
    run.add_argument("--out", default="results/phase1.jsonl")
    report = sub.add_parser("report", help="aggregate a results file into the comparison table")
    report.add_argument("--out", default="results/phase1.jsonl")
    args = parser.parse_args(argv)
    return cmd_run(args) if args.command == "run" else cmd_report(args)


if __name__ == "__main__":
    sys.exit(main())
