# Phase 0 — Foundations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Record baseline Top-1 / NDCG@3 for XGBRanker and rating-based baselines, and add the LLM client plumbing and leak-free race-card serializer that Phases 1–5 build on.

**Architecture:** Pure metric functions in `backend/scripts/ranking_metrics.py` drive `eval_ranker.py`. A new `backend/app/llm/` package holds an `LLMClient` protocol with Ollama and Bedrock implementations, wrapped by a retry + circuit-breaker `ResilientClient`, and a `race_card.py` serializer built on explicit column sets (allowed / forbidden / ignored) that must partition every CSV column. Nothing is wired into routes.

**Tech Stack:** Python 3.13, pandas, httpx (already a dependency), boto3 (new, pinned), pytest, `httpx.MockTransport` for HTTP stubs.

**Spec:** `docs/specs/2026-12-05-phase0-foundations-design.md`

## Global Constraints

- Run everything from `backend/` with `.venv/bin/python` / `.venv/bin/python -m pytest`. Baseline before this plan: **88 tests pass**.
- Existing endpoints, modules and tests stay unchanged (only additive edits to `app/config.py`, `requirements.txt`, `tests/fakes.py`).
- `LLM_ENABLED` defaults to `false`; nothing in `app/main.py` or any router imports `app.llm`.
- CI never calls a real LLM or AWS. Tests use `FakeLLMClient`, `httpx.MockTransport` and a stub Bedrock client.
- Pinned dependencies with a short comment, matching `requirements.txt` style.
- No outcome leakage: nothing sent to an LLM may come from forbidden columns (`runner_position`, `winner`, `runner_bsp`, `runner_rpr`, `runner_tsr`, `rpr_rank`, `tsr_rank`, `rpr_missing`, `tsr_missing`).
- Commit locally on branch `phase-0-foundations`, **no Co-Authored-By trailer**. Do not push or merge.
- Human-only: live Bedrock calls (AWS credentials), deploys.

## Finding that shapes this plan

On the 1,417 single-winner races in `test_races.csv`, picking the highest `runner_rpr` wins 59.7%, highest `runner_tsr` 54.3%, market favorite (`runner_sp_dec`) 39.0%, highest `runner_or` 21.1%. RPR/TSR (Racing Post performance ratings) beating the betting market that decisively strongly suggests they are post-race ratings for the same race, i.e. a leak into both the model's features and any LLM card. Consequences:

1. RPR/TSR and their derivatives are **forbidden** on the race card.
2. `eval_ranker.py` reports single-feature baselines (including RPR/TSR) and an approximate `--mask-ratings` ablation of XGBRanker.
3. Roadmap Phase 2/3 examples that cite `runner_rpr` need revisiting before those phases (flagged in `TAKEAWAYS.md`).

## File Structure

- Create `backend/scripts/ranking_metrics.py` — `top1`, `ndcg_at_k`, `single_winner_races`, `rank_by_column`, `evaluate` (pure, reused by Phase 1).
- Create `backend/scripts/eval_ranker.py` — CLI: XGBRanker, favorite, single-feature baselines, optional ratings mask.
- Create `backend/app/llm/__init__.py` — empty.
- Create `backend/app/llm/client.py` — errors, `LLMResponse`, `LLMClient`, `CircuitBreaker`, `ResilientClient`, `OllamaClient`, `BedrockClient`, `build_client`.
- Create `backend/app/llm/race_card.py` — column sets, `RaceCard`, `build_race_card`.
- Modify `backend/app/config.py` — LLM settings.
- Modify `backend/requirements.txt` — pin boto3.
- Modify `backend/tests/fakes.py` — add `FakeLLMClient`.
- Create tests: `tests/test_ranking_metrics.py`, `tests/test_llm_resilience.py`, `tests/test_llm_ollama.py`, `tests/test_llm_bedrock.py`, `tests/test_llm_config.py`, `tests/test_race_card.py`.
- Modify `TAKEAWAYS.md` — baseline numbers.

---

### Task 1: Ranking metrics and baselines

**Files:**
- Create: `backend/scripts/ranking_metrics.py`
- Test: `backend/tests/test_ranking_metrics.py`

**Interfaces:**
- Produces:
  - `top1(ranked: list[str], winner: str) -> bool`
  - `ndcg_at_k(ranked: list[str], relevance: dict[str, float], k: int = 3) -> float`
  - `single_winner_races(df: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]` (sorted by `race_key`, frames reset-indexed)
  - `rank_by_column(race_df: pd.DataFrame, column: str, ascending: bool) -> list[str] | None` (values `<= 0` are the "missing" sentinel and sort last; `None` if no valid value)
  - `evaluate(races, rank_fn) -> dict` with keys `races`, `excluded`, `top1`, `ndcg3` (`rank_fn(race_df) -> list[str] | None`; `None` excludes the race)

- [ ] **Step 1: Write the failing tests**

`backend/tests/test_ranking_metrics.py`:

```python
import math

import pandas as pd
import pytest

from scripts.ranking_metrics import (
    evaluate,
    ndcg_at_k,
    rank_by_column,
    single_winner_races,
    top1,
)


def race(key, rows):
    """rows: list of (horse, sp, winner)."""
    return pd.DataFrame(
        [{"race_key": key, "runner_horse": h, "runner_sp_dec": sp, "winner": w} for h, sp, w in rows]
    )


def test_top1():
    assert top1(["A", "B"], "A") is True
    assert top1(["B", "A"], "A") is False
    assert top1([], "A") is False


def test_ndcg_at_k_positions():
    rel = {"W": 1.0}
    assert ndcg_at_k(["W", "x", "y"], rel) == pytest.approx(1.0)
    assert ndcg_at_k(["x", "W", "y"], rel) == pytest.approx(1 / math.log2(3))
    assert ndcg_at_k(["x", "y", "W"], rel) == pytest.approx(1 / math.log2(4))
    assert ndcg_at_k(["x", "y", "z", "W"], rel) == 0.0


def test_ndcg_empty_relevance_is_zero():
    assert ndcg_at_k(["a"], {}) == 0.0


def test_single_winner_races_drops_dead_heats_and_winnerless():
    df = pd.concat(
        [
            race("r1", [("A", 2.0, 1), ("B", 3.0, 0)]),
            race("r2", [("A", 2.0, 1), ("B", 3.0, 1)]),  # dead heat
            race("r3", [("A", 2.0, 0), ("B", 3.0, 0)]),  # no winner
        ]
    )
    keys = [k for k, _ in single_winner_races(df)]
    assert keys == ["r1"]


def test_rank_by_column_sentinel_last_and_ties_stable():
    g = race("r", [("A", 0.0, 0), ("B", 5.0, 0), ("C", 2.0, 0), ("D", 2.0, 0)])
    assert rank_by_column(g, "runner_sp_dec", ascending=True) == ["C", "D", "B", "A"]


def test_rank_by_column_descending():
    g = race("r", [("A", 1.0, 0), ("B", 5.0, 0)])
    assert rank_by_column(g, "runner_sp_dec", ascending=False) == ["B", "A"]


def test_rank_by_column_all_missing_is_none():
    g = race("r", [("A", 0.0, 0), ("B", -1.0, 0)])
    assert rank_by_column(g, "runner_sp_dec", ascending=True) is None


def test_evaluate_counts_and_means():
    df = pd.concat(
        [
            race("r1", [("A", 2.0, 1), ("B", 3.0, 0), ("C", 4.0, 0)]),  # fav wins
            race("r2", [("A", 2.0, 0), ("B", 3.0, 1), ("C", 4.0, 0)]),  # fav 2nd
            race("r3", [("A", 0.0, 1), ("B", 0.0, 0)]),  # unpriced -> excluded
        ]
    )
    out = evaluate(
        single_winner_races(df),
        lambda g: rank_by_column(g, "runner_sp_dec", ascending=True),
    )
    assert out["races"] == 2
    assert out["excluded"] == 1
    assert out["top1"] == pytest.approx(0.5)
    assert out["ndcg3"] == pytest.approx((1.0 + 1 / math.log2(3)) / 2)


def test_evaluate_with_no_races():
    out = evaluate([], lambda g: None)
    assert out == {"races": 0, "excluded": 0, "top1": 0.0, "ndcg3": 0.0}
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest tests/test_ranking_metrics.py -v`
Expected: FAIL / collection error (`ModuleNotFoundError: scripts.ranking_metrics`).

- [ ] **Step 3: Implement**

`backend/scripts/ranking_metrics.py`:

```python
"""Ranking metrics and simple baselines over race DataFrames.

Pure functions, no model or network access, so Phase 1's LLM benchmark can
reuse exactly the same scoring as the XGBRanker baseline.
"""

import math

import pandas as pd


def top1(ranked: list[str], winner: str) -> bool:
    return bool(ranked) and ranked[0] == winner


def ndcg_at_k(ranked: list[str], relevance: dict[str, float], k: int = 3) -> float:
    dcg = sum(relevance.get(name, 0.0) / math.log2(i + 2) for i, name in enumerate(ranked[:k]))
    ideal = sorted(relevance.values(), reverse=True)[:k]
    idcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(ideal))
    return dcg / idcg if idcg > 0 else 0.0


def single_winner_races(df: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]:
    """Races with exactly one winner (dead heats and winnerless races are
    dropped), matching the notebook's evaluation set."""
    races = []
    for key, group in df.groupby("race_key", sort=True):
        if (group["winner"] == 1).sum() == 1:
            races.append((key, group.reset_index(drop=True)))
    return races


def rank_by_column(race_df: pd.DataFrame, column: str, ascending: bool) -> list[str] | None:
    """Rank runners by one column. Values <= 0 are this data's "missing"
    sentinel (-1 for ratings, 0 for no price) and sort last; ties keep row
    order. None when no runner has a valid value."""
    valid_mask = race_df[column] > 0
    if not valid_mask.any():
        return None
    valid = race_df[valid_mask].sort_values(column, ascending=ascending, kind="stable")
    rest = race_df[~valid_mask]
    return valid["runner_horse"].tolist() + rest["runner_horse"].tolist()


def evaluate(races, rank_fn) -> dict:
    """Mean Top-1 and NDCG@3 (binary relevance: the winner) over races.

    rank_fn(race_df) returns horse names best-first, or None to exclude the
    race (e.g. no usable price for the favorite baseline)."""
    counted = hits = excluded = 0
    ndcg_total = 0.0
    for _, race_df in races:
        winner = race_df.loc[race_df["winner"] == 1, "runner_horse"].iloc[0]
        ranked = rank_fn(race_df)
        if ranked is None:
            excluded += 1
            continue
        counted += 1
        hits += top1(ranked, winner)
        ndcg_total += ndcg_at_k(ranked, {winner: 1.0}, k=3)
    return {
        "races": counted,
        "excluded": excluded,
        "top1": hits / counted if counted else 0.0,
        "ndcg3": ndcg_total / counted if counted else 0.0,
    }
```

- [ ] **Step 4: Run to verify pass**

Run: `.venv/bin/python -m pytest tests/test_ranking_metrics.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/ranking_metrics.py tests/test_ranking_metrics.py
git commit -m "Add ranking metrics and single-column baselines"
```

---

### Task 2: Baseline eval script and recorded numbers

**Files:**
- Create: `backend/scripts/eval_ranker.py`
- Modify: `backend/tests/test_ranking_metrics.py` (add mask test)
- Modify: `TAKEAWAYS.md`

**Interfaces:**
- Consumes: Task 1 functions; `app.ml.registry._score_and_rank(race_df) -> list[HorseResult]` (`.horse` is the name, list is best-first).
- Produces: `mask_ratings(race_df) -> pd.DataFrame` in `scripts/eval_ranker.py`; CLI `python -m scripts.eval_ranker [--mask-ratings] [--limit N]`.

- [ ] **Step 1: Write the failing test** (append to `tests/test_ranking_metrics.py`)

```python
def test_mask_ratings_neutralizes_rating_columns_without_mutating_input():
    from scripts.eval_ranker import mask_ratings

    g = pd.DataFrame(
        {
            "runner_horse": ["A", "B", "C"],
            "runner_rpr": [100.0, 90.0, -1.0],
            "runner_tsr": [80.0, 70.0, -1.0],
            "rpr_rank": [1.0, 2.0, 3.0],
            "tsr_rank": [1.0, 2.0, 3.0],
            "rpr_missing": [0, 0, 1],
            "tsr_missing": [0, 0, 1],
        }
    )
    masked = mask_ratings(g)
    assert (masked["runner_rpr"] == -1.0).all() and (masked["runner_tsr"] == -1.0).all()
    assert (masked["rpr_missing"] == 1).all() and (masked["tsr_missing"] == 1).all()
    assert (masked["rpr_rank"] == 2.0).all() and (masked["tsr_rank"] == 2.0).all()  # (3+1)/2
    assert g["runner_rpr"].tolist() == [100.0, 90.0, -1.0]  # input untouched
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest tests/test_ranking_metrics.py::test_mask_ratings_neutralizes_rating_columns_without_mutating_input -v`
Expected: FAIL (`ModuleNotFoundError: scripts.eval_ranker`).

- [ ] **Step 3: Implement**

`backend/scripts/eval_ranker.py`:

```python
"""Baseline ranking accuracy over the historical races in test_races.csv.

Usage (from backend/):
    .venv/bin/python -m scripts.eval_ranker
    .venv/bin/python -m scripts.eval_ranker --mask-ratings

Reports Top-1 and NDCG@3 for XGBRanker, the market favorite (lowest
runner_sp_dec), and single-column rankings by RPR / TSR / official rating.

--mask-ratings is an *approximate* ablation: RPR/TSR (Racing Post performance
ratings) look like post-race values for the same race, so it hides them from
XGBRanker (ratings -> -1 sentinel, *_missing -> 1, rating ranks -> field
average) to estimate how much of the accuracy depends on them. The model was
never trained on an all-missing field, so read it as indicative only.
"""

import argparse
from pathlib import Path

import pandas as pd

from scripts.ranking_metrics import evaluate, rank_by_column, single_winner_races

DATA_PATH = Path(__file__).resolve().parent.parent / "app" / "ml" / "data" / "test_races.csv"


def mask_ratings(race_df: pd.DataFrame) -> pd.DataFrame:
    masked = race_df.copy()
    masked["runner_rpr"] = -1.0
    masked["runner_tsr"] = -1.0
    masked["rpr_missing"] = 1
    masked["tsr_missing"] = 1
    neutral_rank = (len(masked) + 1) / 2
    masked["rpr_rank"] = neutral_rank
    masked["tsr_rank"] = neutral_rank
    return masked


def _print_row(label: str, result: dict) -> None:
    print(
        f"{label:<34} races={result['races']:>5}  excluded={result['excluded']:>4}  "
        f"top1={result['top1']:.1%}  ndcg@3={result['ndcg3']:.3f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mask-ratings", action="store_true", help="approximate ablation of RPR/TSR for XGBRanker")
    parser.add_argument("--limit", type=int, default=None, help="only the first N single-winner races")
    args = parser.parse_args()

    from app.ml import registry  # heavy import (loads the model); keep out of module scope

    df = pd.read_csv(DATA_PATH, low_memory=False)
    races = single_winner_races(df)
    if args.limit:
        races = races[: args.limit]
    print(f"{len(races)} single-winner races (of {df['race_key'].nunique()} total)\n")

    def xgb_rank(race_df: pd.DataFrame) -> list[str]:
        frame = mask_ratings(race_df) if args.mask_ratings else race_df
        return [result.horse for result in registry._score_and_rank(frame)]

    label = "XGBRanker (ratings masked)" if args.mask_ratings else "XGBRanker"
    _print_row(label, evaluate(races, xgb_rank))
    _print_row("Favorite (lowest runner_sp_dec)", evaluate(races, lambda g: rank_by_column(g, "runner_sp_dec", True)))
    _print_row("Highest runner_rpr", evaluate(races, lambda g: rank_by_column(g, "runner_rpr", False)))
    _print_row("Highest runner_tsr", evaluate(races, lambda g: rank_by_column(g, "runner_tsr", False)))
    _print_row("Highest runner_or", evaluate(races, lambda g: rank_by_column(g, "runner_or", False)))


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run tests, then a smoke run**

Run: `.venv/bin/python -m pytest tests/test_ranking_metrics.py -v`
Expected: all PASS.
Run: `.venv/bin/python -m scripts.eval_ranker --limit 50`
Expected: prints 5 rows without error.

- [ ] **Step 5: Run the full evals and record the numbers**

Run: `.venv/bin/python -m scripts.eval_ranker` and `.venv/bin/python -m scripts.eval_ranker --mask-ratings`.
Then read `TAKEAWAYS.md` and append a section `## LLM roadmap — Phase 0 baselines (2026-12-05)` containing: both result tables (copied from real output), the race counts, how races were selected, the note that `--mask-ratings` is approximate, and the RPR/TSR leakage finding with the single-feature numbers. State plainly that the notebook's 64.8% and the ~71% figure are likely inflated by those ratings if the masked run drops sharply, and that Roadmap Phase 2/3 examples citing `runner_rpr` must be revisited.

- [ ] **Step 6: Commit**

```bash
git add scripts/eval_ranker.py tests/test_ranking_metrics.py ../TAKEAWAYS.md
git commit -m "Add baseline ranker eval and record Phase 0 numbers"
```

---

### Task 3: LLM client core, resilience wrapper, and fake client

**Files:**
- Create: `backend/app/llm/__init__.py` (empty), `backend/app/llm/client.py`
- Modify: `backend/tests/fakes.py` (append `FakeLLMClient`)
- Test: `backend/tests/test_llm_resilience.py`

**Interfaces:**
- Produces (in `app.llm.client`):
  - `LLMError(Exception)`, `TransientLLMError(LLMError)`, `CircuitOpenError(LLMError)`
  - `@dataclass(frozen=True) LLMResponse(text: str, input_tokens: int, output_tokens: int, latency_s: float)`
  - `LLMClient` Protocol: `complete(self, system: str, user: str) -> LLMResponse`
  - `CircuitBreaker(failure_threshold: int = 5, cooldown_s: float = 30.0, clock=time.monotonic)` with `allow() -> bool`, `record_success() -> None`, `record_failure() -> None`
  - `ResilientClient(inner, retries: int = 1, breaker: CircuitBreaker | None = None, backoff_s: float = 0.5, sleep=time.sleep)`; attribute `.inner`
- Produces (in `tests/fakes.py`): `FakeLLMClient(script)` where each script item is `str`, `LLMResponse`, or an exception instance; records `.calls: list[tuple[str, str]]`.

- [ ] **Step 1: Write the failing tests**

`backend/tests/test_llm_resilience.py`:

```python
import pytest

from app.llm.client import (
    CircuitBreaker,
    CircuitOpenError,
    LLMError,
    ResilientClient,
    TransientLLMError,
)
from tests.fakes import FakeLLMClient


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(script, retries=1, threshold=5, cooldown=30.0):
    clock = Clock()
    fake = FakeLLMClient(script)
    client = ResilientClient(
        fake,
        retries=retries,
        breaker=CircuitBreaker(failure_threshold=threshold, cooldown_s=cooldown, clock=clock),
        sleep=lambda s: None,
    )
    return client, fake, clock


def test_success_passthrough():
    client, fake, _ = make(["hello"])
    assert client.complete("sys", "usr").text == "hello"
    assert fake.calls == [("sys", "usr")]


def test_retries_once_on_transient_then_succeeds():
    client, fake, _ = make([TransientLLMError("boom"), "ok"])
    assert client.complete("s", "u").text == "ok"
    assert len(fake.calls) == 2


def test_gives_up_after_retries():
    client, fake, _ = make([TransientLLMError("a"), TransientLLMError("b")])
    with pytest.raises(TransientLLMError):
        client.complete("s", "u")
    assert len(fake.calls) == 2


def test_permanent_error_is_not_retried():
    client, fake, _ = make([LLMError("bad request")])
    with pytest.raises(LLMError):
        client.complete("s", "u")
    assert len(fake.calls) == 1


def test_permanent_error_does_not_trip_breaker():
    client, fake, _ = make([LLMError("x"), LLMError("y"), "ok"], threshold=2)
    for _ in range(2):
        with pytest.raises(LLMError):
            client.complete("s", "u")
    assert client.complete("s", "u").text == "ok"


def test_breaker_opens_after_threshold_and_fails_fast():
    client, fake, _ = make([TransientLLMError("1"), TransientLLMError("2")], retries=0, threshold=2)
    for _ in range(2):
        with pytest.raises(TransientLLMError):
            client.complete("s", "u")
    with pytest.raises(CircuitOpenError):
        client.complete("s", "u")
    assert len(fake.calls) == 2  # third call never reached the inner client


def test_breaker_half_open_success_closes():
    client, fake, clock = make([TransientLLMError("1"), "ok", "ok2"], retries=0, threshold=1, cooldown=30.0)
    with pytest.raises(TransientLLMError):
        client.complete("s", "u")
    with pytest.raises(CircuitOpenError):
        client.complete("s", "u")
    clock.t = 31.0
    assert client.complete("s", "u").text == "ok"
    assert client.complete("s", "u").text == "ok2"  # closed again


def test_breaker_half_open_failure_reopens_immediately():
    client, fake, clock = make(
        [TransientLLMError("1"), TransientLLMError("2")], retries=0, threshold=3, cooldown=30.0
    )
    breaker = client._breaker
    for _ in range(3):
        breaker.record_failure()  # open it
    clock.t = 31.0
    with pytest.raises(TransientLLMError):
        client.complete("s", "u")  # half-open trial fails
    with pytest.raises(CircuitOpenError):
        client.complete("s", "u")  # reopened without waiting for 3 more failures


def test_fake_client_exhausted_script_fails_loudly():
    fake = FakeLLMClient([])
    with pytest.raises(AssertionError):
        fake.complete("s", "u")
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest tests/test_llm_resilience.py -v`
Expected: FAIL / collection error (`ModuleNotFoundError: app.llm`).

- [ ] **Step 3: Implement**

Create empty `backend/app/llm/__init__.py`, then `backend/app/llm/client.py`:

```python
"""LLM client interface plus a retry/circuit-breaker wrapper.

Sync on purpose: the eval scripts are sync, and a FastAPI route can call
this from a threadpool later. Backends map their own failures onto two
error types so ResilientClient never needs to know about httpx or boto3:
TransientLLMError (timeouts, 5xx, throttling — worth retrying) and
LLMError (bad request, auth — retrying won't help and says nothing about
whether the service is up).
"""

import time
from dataclasses import dataclass
from typing import Protocol


class LLMError(Exception):
    """Permanent failure: do not retry, do not count toward the breaker."""


class TransientLLMError(LLMError):
    """Temporary failure: retry, and count toward the breaker."""


class CircuitOpenError(LLMError):
    """Raised without calling the backend while the breaker is open."""


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    latency_s: float


class LLMClient(Protocol):
    def complete(self, system: str, user: str) -> LLMResponse: ...


class CircuitBreaker:
    """Closed -> open after `failure_threshold` consecutive failures; after
    `cooldown_s` it goes half-open and lets calls through: one success
    closes it, one failure reopens it immediately. Not thread-safe and does
    not limit concurrent half-open trials (fine for scripts; revisit in
    Phase 4 when requests are concurrent)."""

    def __init__(self, failure_threshold: int = 5, cooldown_s: float = 30.0, clock=time.monotonic):
        self._threshold = failure_threshold
        self._cooldown = cooldown_s
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    def allow(self) -> bool:
        if self._opened_at is None:
            return True
        return self._clock() - self._opened_at >= self._cooldown  # half-open

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._opened_at is not None or self._failures >= self._threshold:
            self._opened_at = self._clock()  # (re)open


class ResilientClient:
    def __init__(
        self,
        inner: LLMClient,
        retries: int = 1,
        breaker: CircuitBreaker | None = None,
        backoff_s: float = 0.5,
        sleep=time.sleep,
    ):
        self.inner = inner
        self._retries = retries
        self._breaker = breaker or CircuitBreaker()
        self._backoff_s = backoff_s
        self._sleep = sleep

    def complete(self, system: str, user: str) -> LLMResponse:
        if not self._breaker.allow():
            raise CircuitOpenError("LLM circuit breaker is open")
        attempt = 0
        while True:
            try:
                response = self.inner.complete(system, user)
            except TransientLLMError:
                attempt += 1
                if attempt > self._retries:
                    self._breaker.record_failure()
                    raise
                self._sleep(self._backoff_s)
                continue
            self._breaker.record_success()
            return response
```

Append to `backend/tests/fakes.py` (and add `from app.llm.client import LLMResponse` to its imports):

```python
class FakeLLMClient:
    """Scripted stand-in for an LLMClient. Each call consumes the next
    script item: a str (becomes an LLMResponse), an LLMResponse, or an
    exception instance (raised). Records (system, user) for each call."""

    def __init__(self, script):
        self._script = list(script)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> LLMResponse:
        self.calls.append((system, user))
        if not self._script:
            raise AssertionError("FakeLLMClient script exhausted")
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return LLMResponse(text=item, input_tokens=0, output_tokens=0, latency_s=0.0)
        return item
```

- [ ] **Step 4: Run to verify pass**

Run: `.venv/bin/python -m pytest tests/test_llm_resilience.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/llm tests/fakes.py tests/test_llm_resilience.py
git commit -m "Add LLM client protocol, retry/circuit-breaker wrapper, fake client"
```

---

### Task 4: Ollama client

**Files:**
- Modify: `backend/app/llm/client.py` (append `OllamaClient`)
- Test: `backend/tests/test_llm_ollama.py`

**Interfaces:**
- Consumes: `LLMResponse`, `LLMError`, `TransientLLMError`.
- Produces: `OllamaClient(model: str, base_url: str = "http://localhost:11434", timeout: float = 60.0, transport: httpx.BaseTransport | None = None)` with `complete(system, user) -> LLMResponse`.

- [ ] **Step 1: Write the failing tests**

`backend/tests/test_llm_ollama.py`:

```python
import json

import httpx
import pytest

from app.llm.client import LLMError, OllamaClient, TransientLLMError


def make(handler):
    return OllamaClient(model="m", base_url="http://ollama.test", transport=httpx.MockTransport(handler))


def test_parses_response_and_sends_expected_body():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"message": {"content": "hi"}, "prompt_eval_count": 5, "eval_count": 2}
        )

    resp = make(handler).complete("S", "U")
    assert (resp.text, resp.input_tokens, resp.output_tokens) == ("hi", 5, 2)
    assert resp.latency_s >= 0
    assert seen["path"] == "/api/chat"
    body = seen["body"]
    assert body["model"] == "m" and body["stream"] is False and body["think"] is False
    assert body["messages"] == [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
    ]


def test_timeout_is_transient():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(TransientLLMError):
        make(handler).complete("S", "U")


def test_connection_error_is_transient():
    def handler(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(TransientLLMError):
        make(handler).complete("S", "U")


def test_5xx_is_transient():
    with pytest.raises(TransientLLMError):
        make(lambda r: httpx.Response(503, text="busy")).complete("S", "U")


def test_4xx_is_permanent():
    with pytest.raises(LLMError) as info:
        make(lambda r: httpx.Response(400, text="bad model")).complete("S", "U")
    assert not isinstance(info.value, TransientLLMError)


def test_malformed_body_is_permanent():
    with pytest.raises(LLMError):
        make(lambda r: httpx.Response(200, json={"oops": 1})).complete("S", "U")
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest tests/test_llm_ollama.py -v`
Expected: FAIL (`ImportError: cannot import name 'OllamaClient'`).

- [ ] **Step 3: Implement** (add `import httpx` at the top of `client.py`, then append)

```python
class OllamaClient:
    """Local Ollama via its HTTP chat API. think=False turns off the
    reasoning preamble on thinking models (e.g. Qwen3.x) so responses are
    just the answer; temperature 0 keeps eval runs as repeatable as the
    model allows."""

    def __init__(
        self,
        model: str,
        base_url: str = "http://localhost:11434",
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self._model = model
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def complete(self, system: str, user: str) -> LLMResponse:
        started = time.perf_counter()
        try:
            response = self._http.post(
                "/api/chat",
                json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "stream": False,
                    "think": False,
                    "options": {"temperature": 0},
                },
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientLLMError(f"Ollama unreachable or timed out: {exc}") from exc

        if response.status_code >= 500:
            raise TransientLLMError(f"Ollama server error {response.status_code}")
        if response.status_code >= 400:
            raise LLMError(f"Ollama rejected the request ({response.status_code}): {response.text[:200]}")

        try:
            data = response.json()
            text = data["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError("Unexpected Ollama response shape") from exc

        return LLMResponse(
            text=text,
            input_tokens=int(data.get("prompt_eval_count", 0)),
            output_tokens=int(data.get("eval_count", 0)),
            latency_s=time.perf_counter() - started,
        )
```

- [ ] **Step 4: Run to verify pass**

Run: `.venv/bin/python -m pytest tests/test_llm_ollama.py -v`
Expected: all PASS.

- [ ] **Step 5: Manual smoke against the local Ollama** (not part of CI)

Run:
```bash
.venv/bin/python - <<'E'
from app.llm.client import OllamaClient
r = OllamaClient("qwen3.5:9b", timeout=120).complete("Reply with exactly one word.", "Say ready.")
print(repr(r.text), r.input_tokens, r.output_tokens, round(r.latency_s, 1))
E
```
Expected: a short non-empty reply. If Ollama isn't running, start it (`ollama serve`) or report that the smoke test was skipped. If the reply is empty or contains reasoning text, record that in the final report; do not change the tested request body without re-running the tests.

- [ ] **Step 6: Commit**

```bash
git add app/llm/client.py tests/test_llm_ollama.py
git commit -m "Add Ollama client"
```

---

### Task 5: Bedrock client, `build_client`, settings, pinned boto3

**Files:**
- Modify: `backend/app/llm/client.py` (append `BedrockClient`, `build_client`)
- Modify: `backend/app/config.py`, `backend/requirements.txt`
- Test: `backend/tests/test_llm_bedrock.py`, `backend/tests/test_llm_config.py`

**Interfaces:**
- Produces:
  - `BedrockClient(model_id: str, region: str, timeout: float = 60.0, client=None)` — `client` is an injectable stand-in for `boto3.client("bedrock-runtime")`; `complete(system, user) -> LLMResponse`.
  - `build_client(settings) -> ResilientClient` reading `llm_backend`, `ollama_model`, `ollama_base_url`, `bedrock_model_id`, `bedrock_region`, `llm_timeout_seconds`; raises `ValueError` for an unknown backend or a Bedrock backend with no model id.
  - Settings fields: `llm_enabled: bool = False`, `llm_backend: str = "ollama"`, `ollama_model: str = "qwen3.5:9b"`, `ollama_base_url: str = "http://localhost:11434"`, `bedrock_model_id: str = ""`, `bedrock_region: str = "us-east-1"`, `llm_timeout_seconds: float = 60.0`.

- [ ] **Step 1: Install and pin boto3**

Run: `.venv/bin/pip install boto3==1.44.19`
Append to `backend/requirements.txt`:

```
# Amazon Bedrock runtime client for the hosted-LLM backend (app/llm/client.py).
# Imported lazily inside BedrockClient, so the app and tests start without
# AWS credentials or config.
boto3==1.44.19
```

- [ ] **Step 2: Write the failing tests**

`backend/tests/test_llm_bedrock.py`:

```python
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError

import pytest

from app.llm.client import BedrockClient, LLMError, TransientLLMError


class StubBedrock:
    def __init__(self, response=None, error=None):
        self._response, self._error, self.kwargs = response, error, None

    def converse(self, **kwargs):
        self.kwargs = kwargs
        if self._error:
            raise self._error
        return self._response


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Converse")


def make(stub):
    return BedrockClient(model_id="model-1", region="us-east-1", client=stub)


def test_parses_text_and_usage_and_sends_converse_request():
    stub = StubBedrock(
        {
            "output": {"message": {"content": [{"text": "a"}, {"text": "b"}]}},
            "usage": {"inputTokens": 11, "outputTokens": 3},
        }
    )
    resp = make(stub).complete("S", "U")
    assert (resp.text, resp.input_tokens, resp.output_tokens) == ("ab", 11, 3)
    assert stub.kwargs["modelId"] == "model-1"
    assert stub.kwargs["system"] == [{"text": "S"}]
    assert stub.kwargs["messages"] == [{"role": "user", "content": [{"text": "U"}]}]
    assert stub.kwargs["inferenceConfig"]["temperature"] == 0


@pytest.mark.parametrize(
    "code", ["ThrottlingException", "ModelTimeoutException", "ServiceUnavailableException", "InternalServerException"]
)
def test_transient_aws_errors(code):
    with pytest.raises(TransientLLMError):
        make(StubBedrock(error=client_error(code))).complete("S", "U")


@pytest.mark.parametrize("code", ["ValidationException", "AccessDeniedException"])
def test_permanent_aws_errors(code):
    with pytest.raises(LLMError) as info:
        make(StubBedrock(error=client_error(code))).complete("S", "U")
    assert not isinstance(info.value, TransientLLMError)


def test_network_timeouts_are_transient():
    err = ReadTimeoutError(endpoint_url="https://x")
    with pytest.raises(TransientLLMError):
        make(StubBedrock(error=err)).complete("S", "U")
    err2 = ConnectTimeoutError(endpoint_url="https://x")
    with pytest.raises(TransientLLMError):
        make(StubBedrock(error=err2)).complete("S", "U")


def test_malformed_response_is_permanent():
    with pytest.raises(LLMError):
        make(StubBedrock({"nope": 1})).complete("S", "U")
```

`backend/tests/test_llm_config.py`:

```python
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.llm.client import BedrockClient, OllamaClient, ResilientClient, build_client


def settings(**overrides):
    base = dict(
        llm_backend="ollama",
        ollama_model="qwen3.5:9b",
        ollama_base_url="http://localhost:11434",
        bedrock_model_id="",
        bedrock_region="us-east-1",
        llm_timeout_seconds=60.0,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_llm_settings_default_to_disabled_local():
    s = Settings(mongodb_uri="mongodb://x", jwt_secret="a" * 32, _env_file=None)
    assert s.llm_enabled is False
    assert s.llm_backend == "ollama"
    assert s.ollama_model == "qwen3.5:9b"
    assert s.bedrock_model_id == ""


def test_build_client_ollama():
    client = build_client(settings())
    assert isinstance(client, ResilientClient) and isinstance(client.inner, OllamaClient)


def test_build_client_bedrock_requires_model_id():
    with pytest.raises(ValueError):
        build_client(settings(llm_backend="bedrock"))


def test_build_client_bedrock():
    client = build_client(settings(llm_backend="bedrock", bedrock_model_id="some.model-v1:0"))
    assert isinstance(client.inner, BedrockClient)


def test_build_client_unknown_backend():
    with pytest.raises(ValueError):
        build_client(settings(llm_backend="nope"))
```

- [ ] **Step 3: Run to verify failure**

Run: `.venv/bin/python -m pytest tests/test_llm_bedrock.py tests/test_llm_config.py -v`
Expected: FAIL (`ImportError` for `BedrockClient`; config attributes missing).

- [ ] **Step 4: Implement**

Append to `backend/app/llm/client.py`:

```python
_TRANSIENT_AWS_CODES = {
    "ThrottlingException",
    "ModelTimeoutException",
    "ServiceUnavailableException",
    "InternalServerException",
}


class BedrockClient:
    """Amazon Bedrock via the model-agnostic Converse API. boto3 is imported
    lazily so the app (and tests, which inject a stub) never need AWS
    config. Retries are left to ResilientClient (max_attempts=0 here)."""

    def __init__(self, model_id: str, region: str, timeout: float = 60.0, client=None):
        self._model_id = model_id
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "bedrock-runtime",
                region_name=region,
                config=Config(read_timeout=timeout, connect_timeout=10, retries={"max_attempts": 0}),
            )
        self._client = client

    def complete(self, system: str, user: str) -> LLMResponse:
        from botocore.exceptions import BotoCoreError, ClientError

        started = time.perf_counter()
        try:
            response = self._client.converse(
                modelId=self._model_id,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={"maxTokens": 2048, "temperature": 0},
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in _TRANSIENT_AWS_CODES:
                raise TransientLLMError(f"Bedrock {code}") from exc
            raise LLMError(f"Bedrock error {code}: {exc}") from exc
        except BotoCoreError as exc:  # timeouts, connection failures
            raise TransientLLMError(f"Bedrock transport error: {exc}") from exc

        try:
            text = "".join(block["text"] for block in response["output"]["message"]["content"] if "text" in block)
            usage = response["usage"]
        except (KeyError, TypeError) as exc:
            raise LLMError("Unexpected Bedrock response shape") from exc

        return LLMResponse(
            text=text,
            input_tokens=int(usage.get("inputTokens", 0)),
            output_tokens=int(usage.get("outputTokens", 0)),
            latency_s=time.perf_counter() - started,
        )


def build_client(settings) -> ResilientClient:
    if settings.llm_backend == "ollama":
        inner: LLMClient = OllamaClient(
            model=settings.ollama_model,
            base_url=settings.ollama_base_url,
            timeout=settings.llm_timeout_seconds,
        )
    elif settings.llm_backend == "bedrock":
        if not settings.bedrock_model_id:
            raise ValueError("BEDROCK_MODEL_ID must be set when LLM_BACKEND=bedrock")
        inner = BedrockClient(
            model_id=settings.bedrock_model_id,
            region=settings.bedrock_region,
            timeout=settings.llm_timeout_seconds,
        )
    else:
        raise ValueError(f"Unknown LLM_BACKEND: {settings.llm_backend!r}")
    return ResilientClient(inner)
```

Add to `Settings` in `backend/app/config.py`, after the Stripe fields:

```python
    # LLM layer (see ROADMAP.md). Off by default: with llm_enabled false no
    # route exposes it. "ollama" is the local dev/eval backend; "bedrock" is
    # the hosted production backend and needs bedrock_model_id plus AWS
    # credentials in the environment.
    llm_enabled: bool = False
    llm_backend: str = "ollama"
    ollama_model: str = "qwen3.5:9b"
    ollama_base_url: str = "http://localhost:11434"
    bedrock_model_id: str = ""
    bedrock_region: str = "us-east-1"
    llm_timeout_seconds: float = 60.0
```

- [ ] **Step 5: Run to verify pass, then the whole suite**

Run: `.venv/bin/python -m pytest tests/test_llm_bedrock.py tests/test_llm_config.py -v` — all PASS.
Run: `.venv/bin/python -m pytest -q` — expect all prior 88 tests still pass plus the new ones.

- [ ] **Step 6: Commit**

```bash
git add app/llm/client.py app/config.py requirements.txt tests/test_llm_bedrock.py tests/test_llm_config.py
git commit -m "Add Bedrock client, build_client, and LLM settings"
```

---

### Task 6: Race-card serializer with leakage tests

**Files:**
- Create: `backend/app/llm/race_card.py`
- Test: `backend/tests/test_race_card.py`

**Interfaces:**
- Produces:
  - `ALLOWED_COLUMNS: tuple[str, ...]`, `FORBIDDEN_COLUMNS: frozenset[str]`, `IGNORED_COLUMNS: frozenset[str]` (together they must partition every `test_races.csv` column)
  - `@dataclass(frozen=True) RaceCard(text: str, horses: list[str], label_to_name: dict[str, str])`
  - `build_race_card(race_df: pd.DataFrame, anonymize: bool = False) -> RaceCard`
- Card format: a header block of `column=value` lines for race-level columns, then one line per runner `label: column=value, ...`. Runners sort by `runner_draw` (NaN last), then name. Sentinels (`runner_or <= 0`, `runner_sp_dec <= 0`, NaN) render as `n/a`. Floats render with 2 decimals. Anonymized labels are `Horse A`, `Horse B`, ...; jockey, trainer, course and date are **not** masked (Phase 1 decides whether to).

- [ ] **Step 1: Write the failing tests**

`backend/tests/test_race_card.py`:

```python
import pandas as pd
import pytest

from app.llm.race_card import (
    ALLOWED_COLUMNS,
    FORBIDDEN_COLUMNS,
    IGNORED_COLUMNS,
    build_race_card,
)
from app.ml.registry import DATA_DIR

CSV_COLUMNS = list(pd.read_csv(DATA_DIR / "test_races.csv", nrows=1).columns)


@pytest.fixture(scope="module")
def one_race():
    df = pd.read_csv(DATA_DIR / "test_races.csv", low_memory=False)
    key = df["race_key"].iloc[0]
    return df[df["race_key"] == key].reset_index(drop=True)


def test_column_sets_partition_every_csv_column():
    allowed, forbidden, ignored = set(ALLOWED_COLUMNS), set(FORBIDDEN_COLUMNS), set(IGNORED_COLUMNS)
    assert not (allowed & forbidden) and not (allowed & ignored) and not (forbidden & ignored)
    assert allowed | forbidden | ignored == set(CSV_COLUMNS)  # a new column forces a decision


def test_result_and_post_race_columns_are_forbidden():
    for col in ("runner_position", "winner", "runner_bsp", "runner_rpr", "runner_tsr"):
        assert col in FORBIDDEN_COLUMNS


def test_card_contains_no_forbidden_column_or_result_value(one_race):
    card = build_race_card(one_race)
    for col in FORBIDDEN_COLUMNS:
        assert col not in card.text
    assert "winner" not in card.text and "position" not in card.text


def test_card_never_reads_forbidden_values(one_race):
    poisoned = one_race.copy()
    poisoned["runner_position"] = "LEAK_POSITION"
    poisoned["runner_rpr"] = 987654.0
    poisoned["runner_tsr"] = 876543.0
    poisoned["runner_bsp"] = 765432.0
    text = build_race_card(poisoned).text
    for token in ("LEAK_POSITION", "987654", "876543", "765432"):
        assert token not in text


def test_card_lists_every_runner_once(one_race):
    card = build_race_card(one_race)
    assert sorted(card.horses) == sorted(one_race["runner_horse"])
    for name in card.horses:
        assert card.text.count(f"{name}:") == 1


def test_row_order_does_not_depend_on_input_order(one_race):
    shuffled = one_race.sample(frac=1.0, random_state=1).reset_index(drop=True)
    assert build_race_card(one_race).text == build_race_card(shuffled).text


def test_anonymize_hides_names_and_maps_back(one_race):
    card = build_race_card(one_race, anonymize=True)
    for name in one_race["runner_horse"]:
        assert name not in card.text
    assert card.horses[0] == "Horse A"
    assert sorted(card.label_to_name.values()) == sorted(one_race["runner_horse"])


def test_sentinels_render_as_na():
    df = pd.DataFrame(
        {
            "runner_horse": ["A", "B"],
            "runner_or": [-1.0, 80.0],
            "runner_sp_dec": [0.0, 4.5],
            "runner_draw": [None, 2.0],
            "race_course": ["Ascot", "Ascot"],
        }
    )
    text = build_race_card(df).text
    assert "runner_or=n/a" in text and "runner_sp_dec=n/a" in text and "runner_draw=n/a" in text
    assert "runner_or=80.00" in text and "runner_sp_dec=4.50" in text
```

- [ ] **Step 2: Run to verify failure**

Run: `.venv/bin/python -m pytest tests/test_race_card.py -v`
Expected: FAIL (`ModuleNotFoundError: app.llm.race_card`).

- [ ] **Step 3: Implement**

`backend/app/llm/race_card.py`:

```python
"""Serialize one race into a compact text card for an LLM.

Every column of test_races.csv is classified into exactly one of three
sets (a test enforces the partition, so a new column forces a decision):

- ALLOWED: known before the race and safe to show.
- FORBIDDEN: results or post-race values. runner_rpr / runner_tsr (and
  their ranks and missing flags) are here because they beat the betting
  market's favorite by 15–20 points as a single feature, which means they
  almost certainly are the performance ratings *earned in this race* — see
  TAKEAWAYS.md. runner_bsp is the Betfair price at the off.
- IGNORED: IDs, derived or redundant columns, and aggregates whose
  provenance is unclear.

The card only ever reads ALLOWED columns, so a forbidden value cannot
reach the prompt even if a caller passes extra columns.
"""

from dataclasses import dataclass

import pandas as pd

RACE_COLUMNS = (
    "race_date",
    "race_region",
    "race_course",
    "race_class",
    "race_going",
    "race_surface",
    "race_dist_meters",
    "distance_category",
)

RUNNER_COLUMNS = (
    "runner_age",
    "runner_sex",
    "runner_weight_lbs",
    "runner_draw",
    "runner_headgear",
    "runner_or",
    "runner_sp_dec",
    "runner_jockey",
    "runner_trainer",
    "horse_elo_before",
    "horse_elo_rank",
    "horse_elo_vs_race_avg",
    "sire_win_rate",
    "damsire_win_rate",
    "dam_win_rate",
    "pedigree_score",
)

ALLOWED_COLUMNS = ("runner_horse",) + RACE_COLUMNS + RUNNER_COLUMNS

FORBIDDEN_COLUMNS = frozenset(
    {
        "runner_position",
        "winner",
        "runner_bsp",
        "runner_rpr",
        "runner_tsr",
        "rpr_rank",
        "tsr_rank",
        "rpr_missing",
        "tsr_missing",
    }
)

IGNORED_COLUMNS = frozenset(
    {
        "race_race_id",
        "race_key",
        "sire_avg_rpr",
        "sire_avg_tsr",
        "sire_sample_size",
        "damsire_avg_rpr",
        "damsire_avg_tsr",
        "damsire_sample_size",
        "dam_avg_rpr",
        "dam_avg_tsr",
        "dam_sample_size",
        "elo_bucket",
        "pedigree_quartile",
        "or_rank",
        "elo_rank",
        "or_missing",
    }
)

# Columns where <= 0 means "no value" in this data (-1 official rating, 0 no price).
_NONPOSITIVE_IS_MISSING = {"runner_or", "runner_sp_dec"}


@dataclass(frozen=True)
class RaceCard:
    text: str
    horses: list[str]  # labels as they appear in the card, in card order
    label_to_name: dict[str, str]  # identity unless anonymized


def _format(column: str, value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)) or pd.isna(value):
        return "n/a"
    if column in _NONPOSITIVE_IS_MISSING and value <= 0:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _letters(index: int) -> str:
    # A..Z, then AA, AB, ... (fields larger than 26 are rare but exist)
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def build_race_card(race_df: pd.DataFrame, anonymize: bool = False) -> RaceCard:
    df = race_df.copy()
    if "runner_draw" in df.columns:
        df = df.sort_values(["runner_draw", "runner_horse"], na_position="last", kind="stable")
    else:
        df = df.sort_values("runner_horse", kind="stable")
    df = df.reset_index(drop=True)

    race_cols = [c for c in RACE_COLUMNS if c in df.columns]
    runner_cols = [c for c in RUNNER_COLUMNS if c in df.columns]

    lines = [f"{col}={_format(col, df[col].iloc[0])}" for col in race_cols]
    lines.append(f"runners={len(df)}")
    lines.append("")

    label_to_name: dict[str, str] = {}
    labels: list[str] = []
    for i, name in enumerate(df["runner_horse"]):
        label = f"Horse {_letters(i)}" if anonymize else str(name)
        label_to_name[label] = str(name)
        labels.append(label)
        fields = ", ".join(f"{col}={_format(col, df[col].iloc[i])}" for col in runner_cols)
        lines.append(f"{label}: {fields}")

    return RaceCard(text="\n".join(lines), horses=labels, label_to_name=label_to_name)
```

- [ ] **Step 4: Run to verify pass**

Run: `.venv/bin/python -m pytest tests/test_race_card.py -v`
Expected: all PASS. If `test_column_sets_partition_every_csv_column` fails, a CSV column is unclassified or doubly classified; fix the sets rather than the test.

- [ ] **Step 5: Commit**

```bash
git add app/llm/race_card.py tests/test_race_card.py
git commit -m "Add leak-free race card serializer"
```

---

### Task 7: Final verification and handoff

**Files:**
- Modify: `docs/specs/2026-12-05-phase0-foundations-design.md` (record the RPR/TSR finding and `--mask-ratings`)
- Modify: `ROADMAP.md` (tick Phase 0 boxes; add a one-line note to Phases 2/3 that `runner_rpr` examples must be revisited)

- [ ] **Step 1: Full backend suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all tests pass (88 existing + new). Report the exact count.

- [ ] **Step 2: Confirm additive-only change**

Run: `git diff main --stat -- app tests requirements.txt`
Expected: only the new `app/llm/` files, new test files, and additive edits to `app/config.py`, `requirements.txt`, `tests/fakes.py`. No router or `app/main.py` change.

- [ ] **Step 3: Update spec and roadmap**

In the spec: replace the serializer's `FORBIDDEN_COLUMNS` description with the nine-column set from this plan and add the RPR/TSR finding plus `--mask-ratings` under component 1. In `ROADMAP.md`: tick the Phase 0 checkboxes that are done, and under Phase 2 and Phase 3 add: "Note (Phase 0 finding): `runner_rpr`/`runner_tsr` look post-race and are forbidden on the race card; pick a different example field."

- [ ] **Step 4: Commit and hand back**

```bash
git add ../docs ../ROADMAP.md
git commit -m "Update Phase 0 spec and roadmap with leakage finding"
```

Hand back to Ken: branch `phase-0-foundations` is ready to review and merge; list the baseline numbers; list the human-only follow-ups (live Bedrock smoke test needs AWS credentials and a model id; decision on how to treat the RPR/TSR leakage in the model itself).
