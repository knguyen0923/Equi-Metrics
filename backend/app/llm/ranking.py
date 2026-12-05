"""Ask an LLM to rank a race's runners and validate the answer.

The model's raw reply is untrusted: it must parse as JSON and be an exact
permutation of the race's runners (no missing, duplicate or invented
horses). One retry feeds the specific error back; if that also fails the
result is marked invalid and the caller scores it as a miss.
"""

import json
from collections import Counter
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

SYSTEM_PROMPT = (
    "You are a horse racing analyst. Rank every runner in the race from most to least "
    "likely to win, using only the race card you are given. Reply with JSON only, in the "
    'form {"order": ["<runner>", ...]}, listing every runner exactly once, best first, '
    "using the runner names exactly as written in the card."
)


class LLMRanking(BaseModel):
    order: list[str]


def _extract_json_object(text: str) -> str:
    start = text.find("{")
    if start == -1:
        raise ValueError("no JSON object found in the reply")
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise ValueError("JSON object in the reply is incomplete")


def parse_ranking(text: str) -> LLMRanking:
    try:
        return LLMRanking.model_validate(json.loads(_extract_json_object(text)))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(f'reply is not valid {{"order": [...]}} JSON: {exc}') from exc


def check_permutation(order: list[str], runners: list[str]) -> list[str]:
    errors = []
    counts = Counter(order)
    for name in runners:
        if counts[name] == 0:
            errors.append(f"missing runner: {name}")
    for name, n in counts.items():
        if n > 1:
            errors.append(f"duplicate runner: {name} appears {n} times")
    known = set(runners)
    for name in counts:
        if name not in known:
            errors.append(f"invented runner not in the race: {name}")
    return errors


@dataclass(frozen=True)
class RankResult:
    order: list[str] | None
    valid: bool
    retried: bool
    input_tokens: int
    output_tokens: int
    latency_s: float
    error: str | None


def zero_shot_prompt(card_text: str) -> str:
    return f"Race card:\n{card_text}\n\nRank all runners now."


def few_shot_prompt(card_text: str, examples: list[tuple[str, list[str]]]) -> str:
    parts = []
    for i, (example_card, order) in enumerate(examples, start=1):
        parts.append(
            f"Example {i} race card:\n{example_card}\n"
            f"Example {i} answer (actual finishing order): {json.dumps({'order': order})}"
        )
    parts.append(f"Now the race to rank.\nRace card:\n{card_text}\n\nRank all runners now.")
    return "\n\n".join(parts)


def _problems(text: str, runners: list[str]) -> tuple[list[str] | None, str | None]:
    try:
        order = parse_ranking(text).order
    except ValueError as exc:
        return None, str(exc)
    errors = check_permutation(order, runners)
    if errors:
        return None, "; ".join(errors)
    return order, None


def rank_race(client, system: str, user: str, runners: list[str]) -> RankResult:
    first = client.complete(system, user)
    order, error = _problems(first.text, runners)
    if order is not None:
        return RankResult(order, True, False, first.input_tokens, first.output_tokens, first.latency_s, None)

    retry_user = f"{user}\n\nYour previous answer was invalid: {error}. Reply again with JSON only."
    second = client.complete(system, retry_user)
    tokens_in = first.input_tokens + second.input_tokens
    tokens_out = first.output_tokens + second.output_tokens
    latency = first.latency_s + second.latency_s
    order, error = _problems(second.text, runners)
    if order is not None:
        return RankResult(order, True, True, tokens_in, tokens_out, latency, None)
    return RankResult(None, False, True, tokens_in, tokens_out, latency, error)
