"""Race analyst agent: explains XGBRanker's ranking of a custom field by
calling the model and the data as tools, and returns a fact-checked
RacePreview.

The model stays the source of truth. The agent never ranks horses itself:
every pick must carry the model_rank that predict_field returned, and every
claim is checked against the data by app/llm/validate.py before it is
returned (horse, rank, field, value and any declared comparison).

Loop: each step is one chat call. Tool errors go back to the LLM with a hint
to fix the arguments (one retry); a tool that fails again in a later turn is
disabled. A final answer that fails parsing or validation gets one repair
round with the specific failures. If the repair also fails, the failing
claims are dropped and the result is "partial"; if nothing verified is left,
or anything else goes wrong (step limit, predict_field disabled, LLM down),
it falls back to the bare model ranking with no LLM text.
"""

import json
import time
from dataclasses import dataclass, field

from pydantic import ValidationError

from app.llm.client import CircuitOpenError, LLMError, TransientLLMError
from app.llm.preview import Comparison, Pick, RacePreview, Reason  # noqa: F401  (re-exported)
from app.llm.ranking import _extract_json_object
from app.llm.tools import CITABLE_FIELDS, TOOL_SPECS, ToolError, execute
from app.llm.validate import ValidationReport, build_facts, prune_until_verified, validate_preview
from app.ml import registry

DEFAULT_QUESTION = "Preview this race: which horses does the model favor, and why?"

SYSTEM_PROMPT = f"""You are a horse racing analyst explaining the predictions of a trained ranking model (XGBRanker).
The model is the only source of predictions: never rank horses yourself.

Workflow:
1. Call predict_field with exactly the context and profile_ids you are given.
2. Call horse_profile or jockey_trainer_stats when they help answer the question.
3. Reply with JSON only, no other text, in this form:
{{"picks": [{{"horse": "<name>", "model_rank": <int>, "reasons": [{{"claim": "<one sentence>", "field": "<field name>", "value": <value>, "comparison": null}}]}}], "summary": "<two or three sentences>"}}

Rules:
- 1 to 3 picks, normally the model's top 3, with model_rank exactly as predict_field returned it.
- Every reason cites one field name and that horse's value exactly as it appears in a tool result. Never invent values.
- Give each pick at least one reason from its profile fields (e.g. horse_elo_before, pedigree_score, runner_or) or its
  jockey/trainer stats. win_probability and model_rank only restate the model's output; they explain nothing on their own.
- If a claim compares the horse with others (highest, lowest, best, top, more than, ranks 2nd...), set
  "comparison": {{"kind": "highest" | "lowest" | "rank", "scope": "field" | "picks", "rank": <int, only for kind "rank", 1 = highest>}}.
  To compare two picked horses (e.g. "why A above B"), pick both and use scope "picks".
  Otherwise leave "comparison": null and don't use comparison words (higher, more than, ahead of...).
- Every claim is checked against the data. Claims with wrong values or false or undeclared comparisons are removed.
- Citable fields: {", ".join(sorted(CITABLE_FIELDS))}."""


@dataclass
class AgentResult:
    status: str  # "verified" | "partial" | "fallback"
    preview: RacePreview | None
    model_ranking: list[dict]
    fallback_reason: str | None
    steps: int
    tool_calls: list[dict] = field(default_factory=list)
    repaired: bool = False
    validation_retried: bool = False  # the repair was for failed claims (not a parse error)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    first_report: ValidationReport | None = None  # first validated answer: the "before"
    first_preview: RacePreview | None = None  # that answer, names normalized (for audits)
    final_report: ValidationReport | None = None  # what is returned: the "after"


_NOT_CALLED = "call predict_field with this race's field (the context and profile_ids given) before answering"


def _parse_preview(text: str) -> RacePreview:
    try:
        return RacePreview.model_validate(json.loads(_extract_json_object(text)))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(f"reply is not valid RacePreview JSON: {exc}") from exc


def _first_message(context: dict, profile_ids: list[int], question: str) -> str:
    names = registry.races_frame().loc[profile_ids, "runner_horse"].tolist()
    field_lines = "\n".join(f"- {pid}: {name}" for pid, name in zip(profile_ids, names))
    return (
        f"Question: {question}\n\n"
        f"Race context: {json.dumps(context)}\n\n"
        f"Field (profile_id: horse):\n{field_lines}\n\n"
        f"profile_ids: {json.dumps(profile_ids)}\n"
        "Start by calling predict_field with this context and these profile_ids."
    )


def run_agent(
    client,
    context: dict,
    profile_ids: list[int],
    question: str | None = None,
    max_steps: int = 8,
    execute_tool=execute,
    time_budget_s: float | None = None,
    clock=time.perf_counter,
) -> AgentResult:
    """time_budget_s bounds the whole run: no new LLM call starts after it
    (one already in flight still runs to its own timeout)."""
    started = clock()
    # Ground truth for the checks and the fallback. Also validates the
    # request before any LLM call: a bad field is the caller's error.
    try:
        expected = execute("predict_field", {"context": context, "profile_ids": profile_ids})
    except ToolError as exc:
        raise ValueError(str(exc)) from None
    expected_ids = set(profile_ids)

    messages: list[dict] = [{"role": "user", "content": _first_message(expected["context"], profile_ids, question or DEFAULT_QUESTION)}]
    log: list[dict] = []
    failed_before: set[str] = set()  # tools that failed in an earlier turn
    disabled: set[str] = set()
    called_predict = False
    repaired = False
    validation_retried = False
    facts = build_facts(expected["context"], expected["ranking"])
    first_report: ValidationReport | None = None
    first_preview: RacePreview | None = None
    last_validated: tuple[RacePreview, ValidationReport] | None = None
    tokens = [0, 0]
    steps = 0

    def finish(status, preview=None, reason=None, final_report=None):
        return AgentResult(
            status=status,
            preview=preview,
            model_ranking=expected["ranking"],
            fallback_reason=reason,
            steps=steps,
            tool_calls=log,
            repaired=repaired,
            validation_retried=validation_retried,
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            latency_s=clock() - started,
            first_report=first_report,
            first_preview=first_preview,
            final_report=final_report,
        )

    def give_up(reason: str):
        """Out of retries: return the verified part of the latest validated
        answer, or fall back to the bare ranking."""
        if last_validated is not None:
            pruned = prune_until_verified(*last_validated, facts)
            if pruned is not None:
                return finish("partial", preview=pruned[0], final_report=pruned[1])
            return finish("fallback", reason="no verified claims")
        return finish("fallback", reason=reason)

    while steps < max_steps:
        if time_budget_s is not None and clock() - started >= time_budget_s:
            return give_up(f"time limit ({time_budget_s:.0f}s) reached")
        steps += 1
        try:
            response = client.chat(SYSTEM_PROMPT, messages, TOOL_SPECS)
        except (TransientLLMError, CircuitOpenError) as exc:
            return finish("fallback", reason=f"LLM unavailable: {exc}")
        except LLMError as exc:  # permanent: bad request, unsupported model, bad response
            return finish("fallback", reason=f"LLM error: {exc}")
        tokens[0] += response.input_tokens
        tokens[1] += response.output_tokens

        if response.tool_calls:
            messages.append({"role": "assistant", "content": response.text, "tool_calls": list(response.tool_calls)})
            failed_this_turn: set[str] = set()
            for call in response.tool_calls:
                entry = {"name": call.name, "arguments": call.arguments, "ok": False, "error": None}
                log.append(entry)
                if call.name in disabled:
                    entry["error"] = "disabled"
                    content = {"error": f"{call.name} failed twice and is disabled; answer without it"}
                else:
                    try:
                        result = execute_tool(call.name, call.arguments)
                    except ToolError as exc:
                        entry["error"] = str(exc)
                        failed_this_turn.add(call.name)
                        # Disable only after the LLM has seen an earlier error
                        # from this tool and retried: two bad calls in one turn
                        # still count as the first failure.
                        if call.name in failed_before:
                            disabled.add(call.name)
                            content = {"error": f"{exc}. {call.name} has failed twice and is now disabled."}
                        else:
                            content = {"error": str(exc), "hint": "fix the arguments and call the tool again"}
                    else:
                        entry["ok"] = True
                        content = result
                        if (
                            call.name == "predict_field"
                            and result["context"] == expected["context"]
                            and {r["profile_id"] for r in result["ranking"]} == expected_ids
                        ):
                            called_predict = True
                messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": json.dumps(content)})
                if "predict_field" in disabled:
                    return finish("fallback", reason="predict_field failed twice")
            failed_before |= failed_this_turn
            continue

        # A reply with no tool calls is the final answer.
        validation_failed = False
        try:
            parsed = _parse_preview(response.text)
        except ValueError as exc:
            errors = [str(exc)]
        else:
            if not called_predict:
                errors = [_NOT_CALLED]
            else:
                preview, report = validate_preview(parsed, facts)
                if first_report is None:
                    first_report, first_preview = report, preview
                if report.ok:
                    return finish("verified", preview=preview, final_report=report)
                last_validated = (preview, report)
                errors = report.errors
                validation_failed = True
        if repaired:
            return give_up("invalid final answer after repair: " + "; ".join(errors))
        if steps >= max_steps:  # no step left to ask for a repair
            return give_up(f"invalid final answer at step limit ({max_steps}): " + "; ".join(errors))
        repaired = True
        validation_retried = validation_failed
        messages.append({"role": "assistant", "content": response.text})
        messages.append(
            {
                "role": "user",
                "content": "Your answer was rejected:\n"
                + "\n".join(f"- {e}" for e in errors)
                + "\nFix these (or drop the claims you can't support) and reply with the corrected JSON only.",
            }
        )

    return give_up(f"step limit ({max_steps}) reached")
