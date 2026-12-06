"""Fact-check a RacePreview against the data before anyone sees it.

Every reason is checked: the horse is in the field, its model_rank is the
registry's, the field is citable (never a post-race column), the value
matches that horse's data, and any comparison it declares ("highest Elo in
the field") is true and agrees with the claim's wording. Claim text that
compares without declaring it is rejected, because a real value with a
false comparison is exactly what the Phase 2 eval found (13/28 superlatives
true while 179/180 values were right).

Facts come from the same tools the agent calls, so the validator and the
agent can't disagree about what the data says.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.llm.preview import Comparison, RacePreview
from app.llm.race_card import _COUNTRY_SUFFIX, FORBIDDEN_COLUMNS
from app.llm.tools import CITABLE_FIELDS, CONTEXT_FIELDS, ToolError, execute

_JOCKEY_FIELDS = {"jockey_rides", "jockey_wins", "jockey_win_rate"}
_TRAINER_FIELDS = {"trainer_runs", "trainer_wins", "trainer_win_rate"}
_PEOPLE_FIELDS = _JOCKEY_FIELDS | _TRAINER_FIELDS
_MISSING_WORDS = {"", "n/a", "na", "none", "null", "unknown"}

# Comparison wording: superlatives, bare comparatives, "than", and verbs like
# "outranks" / "tops". Deliberately broad: an undeclared comparison costs one
# retry, a missed one ships an unchecked claim.
_COMPARISON_WORDS = re.compile(
    r"\b(highest|lowest|best|worst|strongest|weakest|top|tops|topped|most|least|leading|leads|greatest|"
    r"biggest|smallest|largest|higher|lower|stronger|weaker|better|worse|greater|bigger|smaller|"
    r"superior|inferior|ahead|behind|outrank\w*|outperform\w*|outclass\w*|beats?|surpass\w*|exceed\w*|"
    r"than)\b",
    re.IGNORECASE,
)
# Ordinary phrases that contain those words but compare nothing.
_NOT_COMPARISONS = re.compile(r"\b(most recent(ly)?|more recent(ly)?|rather than|other than)\b", re.IGNORECASE)
# Phrases about the model's own ranking, allowed for the model's rank-1 horse.
_TOP_RANK_PHRASES = re.compile(
    r"\b(the model'?s )?(top|first)[- ](pick|choice|selection|rank(ed)?|spot)\b|\branked top\b", re.IGNORECASE
)
_HIGH_WORDS = {"highest", "best", "strongest", "top", "most", "greatest", "leading", "biggest", "largest"}
_LOW_WORDS = {"lowest", "worst", "weakest", "least", "smallest"}
_FIELD_WORDS = re.compile(
    r"\b(field|race|all (runners|horses)|every (runner|horse)|any other|others|rivals|competitors|everyone|whole)\b",
    re.IGNORECASE,
)
_PICK_WORDS = re.compile(r"\b(picks?|selections?|top (two|three|2|3))\b", re.IGNORECASE)
_ORDINAL_WORDS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
_ORDINALS = ("first", "second", "third")
_VARIANTS = 4  # jockey/trainer stats: unfiltered, surface, distance, both


@dataclass
class FieldFacts:
    context: dict
    ranking: list[dict]
    _people: dict = field(default_factory=dict, repr=False)

    def people_stats(self, name: str | None) -> list[dict | None]:
        """Four stat dicts (or None) for one jockey/trainer, in a fixed order:
        unfiltered, this race's surface, its distance category, both. The LLM
        may have called the tool with any of those filters. Computed on first use."""
        if not name:
            return [None] * _VARIANTS
        if name not in self._people:
            surface, distance = self.context.get("surface"), self.context.get("distance_category")
            variants: list[dict | None] = []
            for filters in ({}, {"surface": surface}, {"distance_category": distance}, {"surface": surface, "distance_category": distance}):
                try:
                    out = execute("jockey_trainer_stats", {"name": name, **filters})
                except ToolError:
                    variants.append(None)
                    continue
                variants.append({**(out["jockey"] or {}), **(out["trainer"] or {})})
            self._people[name] = variants
        return self._people[name]


def build_facts(context: dict, ranking: list[dict]) -> FieldFacts:
    return FieldFacts(context=dict(context), ranking=list(ranking))


@dataclass(frozen=True)
class ClaimCheck:
    pick: int
    reason: int
    horse: str
    field: str
    ok: bool
    errors: tuple[str, ...]


@dataclass
class ValidationReport:
    checks: list[ClaimCheck]
    errors: list[str]

    @property
    def total_claims(self) -> int:
        return len(self.checks)

    @property
    def unsupported_claims(self) -> int:
        return sum(1 for c in self.checks if not c.ok)

    @property
    def ok(self) -> bool:
        return not self.errors and self.unsupported_claims == 0


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _decimals(text: str) -> int:
    exponent = Decimal(text).as_tuple().exponent
    return max(0, -exponent) if isinstance(exponent, int) else 0


def _value_matches(field_name: str, cited, actual) -> bool:
    """Numbers match when the data, rounded to the precision the claim uses,
    equals the cited number (1535 and 1535.3 both match 1535.307; 0.8 does not
    match 0.0). *_win_rate may also be cited as a percentage."""
    if actual is None:
        return cited is None or (isinstance(cited, str) and cited.strip().lower() in _MISSING_WORDS)
    if cited is None or (isinstance(cited, bool) and not isinstance(actual, bool)):
        return False
    if _is_number(actual):
        text = cited.strip().rstrip("%").strip() if isinstance(cited, str) else repr(cited)
        try:
            number, places = float(text), _decimals(text)
        except (TypeError, ValueError, InvalidOperation):
            return False
        if abs(number - actual) <= 0.5 * 10**-places + 1e-9:
            return True
        return field_name.endswith("_win_rate") and abs(number / 100 - actual) <= 0.5 * 10 ** -(places + 2) + 1e-9
    return str(cited).strip().casefold() == str(actual).strip().casefold()


def _name_lookup(ranking: list[dict]) -> dict[str, str]:
    lookup = {r["horse"]: r["horse"] for r in ranking}
    short: dict[str, list[str]] = {}
    for r in ranking:
        short.setdefault(_COUNTRY_SUFFIX.sub("", r["horse"]), []).append(r["horse"])
    for name, full in short.items():
        if len(full) == 1:
            lookup.setdefault(name, full[0])
    return lookup


def _person(row: dict, field_name: str) -> str | None:
    return row.get("runner_jockey") if field_name in _JOCKEY_FIELDS else row.get("runner_trainer")


def _value_variants(facts: FieldFacts, row: dict, field_name: str) -> list:
    """The horse's value for a field, one entry per data variant. Only
    jockey/trainer fields have several variants (filters); the rest have one."""
    if field_name in _PEOPLE_FIELDS:
        return [(stats or {}).get(field_name) for stats in facts.people_stats(_person(row, field_name))]
    if field_name in CONTEXT_FIELDS and field_name not in row:
        return [facts.context.get(field_name)]
    return [row.get(field_name)]


def _matching_variants(facts: FieldFacts, row: dict, field_name: str, cited) -> list[int]:
    """Indices of the data variants whose value matches the cited value."""
    stats = facts.people_stats(_person(row, field_name)) if field_name in _PEOPLE_FIELDS else [{}]
    values = _value_variants(facts, row, field_name)
    return [k for k, (v, s) in enumerate(zip(values, stats)) if s is not None and _value_matches(field_name, cited, v)]


def _check_value(facts: FieldFacts, row: dict, field_name: str, cited) -> str | None:
    horse = row["horse"]
    if _matching_variants(facts, row, field_name, cited):
        return None
    if field_name in _PEOPLE_FIELDS:
        person = _person(row, field_name)
        stats = facts.people_stats(person)
        available = [v for v, s in zip(_value_variants(facts, row, field_name), stats) if s]
        if not available:
            return f"{horse}: no {field_name} data for {person!r}"
        return f"{horse}: {field_name} for {person} is {available[0]!r} in the data, not {cited!r}"
    actual = _value_variants(facts, row, field_name)[0]
    return f"{horse}: {field_name} is {actual!r} in the data, not {cited!r}"


def data_for(facts: FieldFacts, row: dict, field_name: str, cited) -> tuple:
    """(data value, filter label) behind a verified claim, for display: the
    real value rather than the LLM's copy of it (which may be a percentage or
    a string), and for jockey/trainer stats the filter it came from, e.g.
    the race's surface. The label is None for unfiltered data."""
    matches = _matching_variants(facts, row, field_name, cited)
    variant = matches[0] if matches else 0
    value = _value_variants(facts, row, field_name)[variant]
    surface, distance = facts.context.get("surface"), facts.context.get("distance_category")
    labels = [None, surface, distance, f"{surface}, {distance}"]
    return value, (labels[variant] if field_name in _PEOPLE_FIELDS else None)


def _compare(horse: str, field_name: str, value, scope_values: list, comparison: Comparison) -> str | None:
    if any(not _is_number(v) for v in scope_values) or (value is not None and not _is_number(value)):
        return f"{field_name} is not numeric, so it can't be compared"
    if value is None:
        return f"{horse} has no {field_name} value to compare"
    scope = "field" if comparison.scope == "field" else "picks"
    if comparison.kind == "highest" and value < max(scope_values):
        return f"{horse} is not the highest {field_name} in the {scope} ({value} vs {max(scope_values)})"
    if comparison.kind == "lowest" and value > min(scope_values):
        return f"{horse} is not the lowest {field_name} in the {scope} ({value} vs {min(scope_values)})"
    if comparison.kind == "rank":
        actual = 1 + sum(1 for v in scope_values if v > value)  # ties share the better rank
        if actual != comparison.rank:
            return f"{horse} is rank {actual} for {field_name} in the {scope}, not {comparison.rank}"
    return None


def _check_comparison(
    facts: FieldFacts, row: dict, field_name: str, comparison: Comparison, scope_rows: list[dict], cited
) -> str | None:
    """True if it holds in a consistent data variant (e.g. all jockeys' stats
    filtered by this race's surface) whose value is the one cited, so a
    claim can't cite the overall rate and borrow the surface ranking."""
    if field_name == "model_rank":
        return "model_rank is already a ranking; don't declare a comparison on it"
    variants = list(range(_VARIANTS if field_name in _PEOPLE_FIELDS else 1))
    variants = _matching_variants(facts, row, field_name, cited) or variants
    first_error = None
    for variant in variants:
        value = _value_variants(facts, row, field_name)[variant]
        scope_values = [_value_variants(facts, r, field_name)[variant] for r in scope_rows]
        error = _compare(row["horse"], field_name, value, [v for v in scope_values if v is not None], comparison)
        if error is None:
            return None
        first_error = first_error or error
    return first_error


def _wording_matches(claim: str, comparison: Comparison) -> str | None:
    """The declared comparison must say what the sentence says."""
    words = set(re.findall(r"[a-z0-9]+", claim.lower()))
    if comparison.kind == "highest" and words & _LOW_WORDS and not words & _HIGH_WORDS:
        return f"claim {claim!r} says lowest but the comparison declares highest"
    if comparison.kind == "lowest" and words & _HIGH_WORDS and not words & _LOW_WORDS:
        return f"claim {claim!r} says highest but the comparison declares lowest"
    if comparison.scope == "picks" and _FIELD_WORDS.search(claim) and not _PICK_WORDS.search(claim):
        return f"claim {claim!r} talks about the whole field but the comparison is only among the picks"
    if comparison.kind == "rank":
        said = {_ORDINAL_WORDS[w] for w in words if w in _ORDINAL_WORDS}
        if said and comparison.rank not in said:
            return f"claim {claim!r} says rank {min(said)} but the comparison declares rank {comparison.rank}"
    return None


def _strip_names(claim: str, facts: FieldFacts) -> str:
    """Horse, jockey and trainer names ("Top Star", "Jim & Suzi Best") are not comparisons."""
    names = set()
    for row in facts.ranking:
        for key in ("horse", "runner_jockey", "runner_trainer"):
            if row.get(key):
                names.add(str(row[key]))
                names.add(_COUNTRY_SUFFIX.sub("", str(row[key])))
    for name in sorted(names, key=len, reverse=True):
        claim = re.sub(re.escape(name), " ", claim, flags=re.IGNORECASE)
    return claim


def _undeclared_comparison(claim: str, field_name: str, model_rank: int, facts: FieldFacts) -> bool:
    text = _NOT_COMPARISONS.sub(" ", _strip_names(claim, facts))
    if model_rank == 1:
        text = _TOP_RANK_PHRASES.sub(" ", text)
    return bool(_COMPARISON_WORDS.search(text))


def validate_preview(preview: RacePreview, facts: FieldFacts) -> tuple[RacePreview, ValidationReport]:
    """Returns the preview with horse names normalized to the field's full
    names, and a report with one ClaimCheck per reason."""
    names = _name_lookup(facts.ranking)
    rows = {r["horse"]: r for r in facts.ranking}
    resolved = [names.get(p.horse) for p in preview.picks]

    # Pick-level checks first, so picks-scope comparisons only use valid, distinct picks.
    pick_errors: list[list[str]] = []
    valid_rows: list[dict] = []
    seen: set[str] = set()
    for pick, full in zip(preview.picks, resolved):
        problems = []
        if full is None:
            problems.append(f"{pick.horse!r} is not in this field")
        else:
            if full in seen:
                problems.append(f"{full} is picked twice")
            seen.add(full)
            if pick.model_rank != rows[full]["model_rank"]:
                problems.append(f"{full} has model_rank {rows[full]['model_rank']}, not {pick.model_rank}")
        if not problems:
            valid_rows.append(rows[full])
        pick_errors.append(problems)

    checks: list[ClaimCheck] = []
    errors: list[str] = []
    picks = []
    for p_index, (pick, full) in enumerate(zip(preview.picks, resolved)):
        errors.extend(pick_errors[p_index])
        for r_index, reason in enumerate(pick.reasons):
            reason_errors = list(pick_errors[p_index])
            if full is not None:
                row = rows[full]
                if reason.field in FORBIDDEN_COLUMNS:
                    reason_errors.append(f"field {reason.field!r} is a post-race value and can't be cited")
                elif reason.field not in CITABLE_FIELDS:
                    reason_errors.append(f"field {reason.field!r} is not a citable field")
                else:
                    problem = _check_value(facts, row, reason.field, reason.value)
                    if problem:
                        reason_errors.append(problem)
                    if reason.comparison is not None:
                        scope_rows = facts.ranking if reason.comparison.scope == "field" else valid_rows
                        for problem in (
                            _check_comparison(facts, row, reason.field, reason.comparison, scope_rows, reason.value),
                            _wording_matches(reason.claim, reason.comparison),
                        ):
                            if problem:
                                reason_errors.append(f"{full}: {problem}" if not problem.startswith(full) else problem)
                    elif _undeclared_comparison(reason.claim, reason.field, row["model_rank"], facts):
                        reason_errors.append(
                            f"{full}: claim {reason.claim!r} makes a comparison; declare it in \"comparison\" or remove it"
                        )
            errors.extend(e for e in reason_errors if e not in pick_errors[p_index])
            checks.append(
                ClaimCheck(p_index, r_index, full or pick.horse, reason.field, not reason_errors, tuple(reason_errors))
            )
        picks.append(pick.model_copy(update={"horse": full}) if full else pick)

    unique_errors = list(dict.fromkeys(errors))
    return preview.model_copy(update={"picks": picks}), ValidationReport(checks=checks, errors=unique_errors)


def ranking_summary(ranking: list[dict]) -> str:
    parts = [f"{r['horse']} {_ORDINALS[i]} ({r['win_probability']}%)" for i, r in enumerate(ranking[:3])]
    return f"The model ranks {', '.join(parts[:-1])} and {parts[-1]}."


def prune(preview: RacePreview, report: ValidationReport, ranking: list[dict]) -> RacePreview | None:
    """Keep only verified reasons (and picks that still have one). The
    summary is free text that may repeat a dropped claim, so it is replaced
    by a deterministic one from the model ranking. None if nothing is left.
    Dropping picks can change picks-scope comparisons, so callers re-validate
    (see prune_until_verified)."""
    ok = {(c.pick, c.reason) for c in report.checks if c.ok}
    picks = []
    for p_index, pick in enumerate(preview.picks):
        reasons = [r for r_index, r in enumerate(pick.reasons) if (p_index, r_index) in ok]
        if reasons:
            picks.append(pick.model_copy(update={"reasons": reasons}))
    if not picks:
        return None
    return RacePreview(picks=picks, summary=ranking_summary(ranking))


def prune_until_verified(
    preview: RacePreview, report: ValidationReport, facts: FieldFacts
) -> tuple[RacePreview, ValidationReport] | None:
    """Prune and re-validate until every remaining claim verifies (each round
    removes at least one claim, so this ends)."""
    while True:
        pruned = prune(preview, report, facts.ranking)
        if pruned is None:
            return None
        preview, report = validate_preview(pruned, facts)
        if report.ok:
            return preview, report
