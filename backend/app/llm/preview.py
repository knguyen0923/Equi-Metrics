"""RacePreview: the structured output of the race analyst agent.

Each reason cites one data field and its value, and may declare a
comparison ("highest Elo in the field", "2nd-best pedigree among the picks")
so the validator can check the comparison as well as the value.
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Comparison(BaseModel):
    kind: Literal["highest", "lowest", "rank"]
    scope: Literal["field", "picks"] = "field"
    rank: int | None = Field(default=None, ge=1, description="1 = highest. Required when kind is 'rank'.")

    @model_validator(mode="after")
    def _rank_only_for_rank_kind(self):
        if self.kind == "rank" and self.rank is None:
            raise ValueError("rank is required when kind is 'rank'")
        if self.kind != "rank" and self.rank is not None:
            raise ValueError("rank is only allowed when kind is 'rank'")
        return self


class Reason(BaseModel):
    claim: str = Field(min_length=1)
    field: str
    value: str | float | int | bool | None
    comparison: Comparison | None = None


class Pick(BaseModel):
    horse: str
    model_rank: int = Field(ge=1)
    reasons: list[Reason] = Field(min_length=1)


class RacePreview(BaseModel):
    picks: list[Pick] = Field(min_length=1, max_length=3)
    summary: str = Field(min_length=1)
