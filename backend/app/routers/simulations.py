# All /simulations/* endpoints: running a custom-race simulation, fetching a
# logged-in user's history, and the static model-evaluation stats table.
import asyncio
import logging
from datetime import datetime, timezone
from functools import lru_cache
from typing import Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool

from app.config import settings
from app.db import get_simulations_collection
from app.llm.agent import run_agent
from app.llm.client import build_client
from app.llm.evidence import evidence
from app.llm.validate import build_facts, data_for, ranking_summary
from app.ml import registry
from app.models.simulation import (
    CustomRaceRequest,
    HistoryDetail,
    HistoryItem,
    HorseProfile,
    HorseResult,
    ModelStat,
    PreviewAvailability,
    PreviewPick,
    PreviewReason,
    RaceContextOptions,
    RacePreviewResponse,
    SimulationRunResponse,
)
from app.rate_limit import limiter
from app.security import get_current_user, get_optional_user, require_tier

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/simulations", tags=["simulations"])


async def _save_and_respond(
    user: Optional[dict],
    date: str,
    course: str,
    results: list[HorseResult],
    simulations_collection,
) -> SimulationRunResponse:
    saved_id = None
    if user is not None:
        doc = {
            "user_id": user["_id"],
            "date": date,
            "course": course,
            "model": results[0].model if results else "XGBRanker",
            "results": [r.model_dump() for r in results],
            "created_at": datetime.now(timezone.utc),
        }
        inserted = await simulations_collection.insert_one(doc)
        saved_id = str(inserted.inserted_id)

    return SimulationRunResponse(
        id=saved_id,
        date=date,
        results=results,
        saved=user is not None,
    )


# Static model-evaluation metrics from the training notebook. Moved server-side
# so the frontend has a single source of truth instead of a hardcoded table.
# CatBoost/LightGBM/the neural network were never exported to a loadable
# model file (see app/ml/registry.py's module docstring), so only
# XGBRanker actually runs — the others are kept here for reference only.
_MODEL_STATS = [
    ModelStat(model="XGBRanker", top1="60.89%", ndcg3="81.96%", ndcg5="83.05%", ndcg10="84.75%"),
    ModelStat(model="CatBoost Ranker", top1="46.97%", ndcg3="83.17%", ndcg5="84.23%", ndcg10="85.62%"),
    ModelStat(model="LightGBM Ranker", top1="45.80%", ndcg3="52.84%", ndcg5="54.59%", ndcg10="55.17%"),
    ModelStat(model="Neural Network Ranker", top1="52.01%", ndcg3="76.34%", ndcg5="77.84%", ndcg10="81.24%"),
]


@router.get("/stats", response_model=list[ModelStat])
async def get_stats():
    return _MODEL_STATS


@router.get("/race-context-options", response_model=RaceContextOptions)
async def get_race_context_options():
    return registry.get_race_context_options()


# Plain def (not async): the pandas search is CPU work, so FastAPI runs it
# in the threadpool instead of blocking the event loop for every request.
@router.get("/horses", response_model=list[HorseProfile])
def get_horses(
    search: str = Query(default="", max_length=100),
    limit: int = Query(default=20, ge=1, le=500),
    # race_class/random back the frontend's "Populate Random"/"Populate
    # Class 1" quick-fill buttons — a plain name search never sets these.
    race_class: Optional[str] = Query(default=None, max_length=50),
    random: bool = Query(default=False),
):
    return registry.search_horses(search=search, limit=limit, race_class=race_class, random_order=random)


@router.post("/custom-run", response_model=SimulationRunResponse)
@limiter.limit("20/minute")
async def run_custom_simulation(
    request: Request,
    payload: CustomRaceRequest,
    # get_optional_user (not get_current_user): running a simulation doesn't
    # require login. Whether `user` ends up set just decides whether the
    # result gets saved to history below.
    user: Optional[dict] = Depends(get_optional_user),
    simulations_collection=Depends(get_simulations_collection),
):
    context = {
        "course": payload.course,
        "going": payload.going,
        "race_class": payload.race_class,
        "region": payload.region,
        "surface": payload.surface,
        "distance_category": payload.distance_category,
    }
    # Too few/duplicate/unknown horses all raise ValueError, turned into a
    # 400 by the app-wide handler in main.py rather than a try/except here.
    results = registry.predict_custom(context, payload.profile_ids)
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return await _save_and_respond(
        user,
        date,
        course=f"{payload.course} (custom)",
        results=results,
        simulations_collection=simulations_collection,
    )


@router.get("/history", response_model=list[HistoryItem])
async def get_history(
    limit: int = Query(default=20, ge=1, le=100),
    skip: int = Query(default=0, ge=0, le=100_000),
    # get_current_user (not optional): unlike /custom-run, viewing history
    # always requires being logged in — there's nothing to show otherwise.
    user: dict = Depends(get_current_user),
    simulations_collection=Depends(get_simulations_collection),
):
    cursor = (
        simulations_collection.find({"user_id": user["_id"]})
        # Most recent first; _id breaks ties so pages never repeat or skip rows.
        .sort([("created_at", -1), ("_id", -1)])
        .skip(skip)
        .limit(limit)
    )
    items = []
    async for doc in cursor:
        # The "winner" shown in the history table is just the top-ranked
        # horse from that run's saved results.
        winner = doc["results"][0]["horse"] if doc.get("results") else "—"
        items.append(
            HistoryItem(
                id=str(doc["_id"]),
                date=doc["date"],
                track=doc["course"],
                model=doc["model"],
                winner=winner,
            )
        )
    return items


@router.get("/history/{sim_id}", response_model=HistoryDetail)
async def get_history_detail(
    sim_id: str,
    # Scoped to the logged-in user (not just any valid id) so one user
    # can't view another's saved simulation by guessing/incrementing ids.
    user: dict = Depends(get_current_user),
    simulations_collection=Depends(get_simulations_collection),
):
    try:
        object_id = ObjectId(sim_id)
    except InvalidId:
        raise HTTPException(status_code=400, detail="Invalid simulation id")

    doc = await simulations_collection.find_one({"_id": object_id, "user_id": user["_id"]})
    if doc is None:
        raise HTTPException(status_code=404, detail="Simulation not found")

    return HistoryDetail(
        id=str(doc["_id"]),
        date=doc["date"],
        track=doc["course"],
        model=doc["model"],
        results=doc["results"],
    )


# --- Race preview ----------------------------------------------------------
#
# An LLM agent explains the model's ranking of a custom field, and every
# claim is fact-checked before it's returned (app/llm/agent.py,
# app/llm/validate.py). Off unless LLM_ENABLED is set: production keeps it
# off (the local Ollama backend isn't reachable from Render), so this is
# demoed locally.

_UNAVAILABLE_MESSAGE = (
    "We couldn't produce a verified preview for this race. The model's ranking above is unaffected."
)


def _require_llm_enabled() -> None:
    # Listed first in the endpoint's dependencies, so a disabled feature is
    # a 404 before any auth check reveals that the route exists.
    if not settings.llm_enabled:
        raise HTTPException(status_code=404, detail="Not Found")


_BUSY_MESSAGE = "Race previews are busy right now. Please try again in a minute."
_PREVIEW_SLOTS = asyncio.Semaphore(settings.llm_max_concurrent_previews)


@lru_cache(maxsize=1)
def _cached_client():
    return build_client(settings)


def get_llm_client():
    """One client per process, built from settings (LLM_BACKEND etc.). Tests
    override this dependency with a scripted fake. A misconfiguration is a
    server problem (503), not the caller's (main.py maps ValueError to 400)."""
    try:
        return _cached_client()
    except ValueError:
        logger.exception("Race preview LLM client is misconfigured")
        raise HTTPException(status_code=503, detail="Race previews aren't configured correctly.") from None


get_llm_client.cache_clear = _cached_client.cache_clear


@router.get("/preview/available", response_model=PreviewAvailability)
async def preview_available():
    return PreviewAvailability(enabled=settings.llm_enabled)


@router.post("/preview", response_model=RacePreviewResponse)
@limiter.limit("5/minute")
async def generate_preview(
    request: Request,
    payload: CustomRaceRequest,
    _enabled: None = Depends(_require_llm_enabled),
    user: dict = Depends(require_tier("paid")),
    llm_client=Depends(get_llm_client),
):
    context = {
        "course": payload.course,
        "going": payload.going,
        "race_class": payload.race_class,
        "region": payload.region,
        "surface": payload.surface,
        "distance_category": payload.distance_category,
    }
    # The LLM client is sync, so the agent runs in a worker thread, at most
    # llm_max_concurrent_previews at a time and within a time budget. An
    # invalid field raises ValueError -> 400 via main.py's handler.
    if _PREVIEW_SLOTS.locked():
        raise HTTPException(status_code=503, detail=_BUSY_MESSAGE)
    async with _PREVIEW_SLOTS:
        result = await run_in_threadpool(
            run_agent,
            llm_client,
            context,
            payload.profile_ids,
            time_budget_s=settings.llm_preview_time_budget_seconds,
        )

    cost = (
        result.input_tokens * settings.llm_price_input_per_mtok
        + result.output_tokens * settings.llm_price_output_per_mtok
    ) / 1_000_000
    logger.info(
        "race_preview status=%s steps=%d input_tokens=%d output_tokens=%d latency_s=%.1f cost_usd=%.6f user=%s",
        result.status,
        result.steps,
        result.input_tokens,
        result.output_tokens,
        result.latency_s,
        cost,
        user["_id"],
    )

    summary = ranking_summary(result.model_ranking)
    if result.preview is None:
        return RacePreviewResponse(status="unavailable", picks=[], summary=summary, message=_UNAVAILABLE_MESSAGE)
    # Evidence labels show the verified data value (not the LLM's copy of
    # it) and, for jockey/trainer stats, which filter it came from.
    facts = build_facts(context, result.model_ranking)
    rows = {row["horse"]: row for row in result.model_ranking}

    def to_reason(pick, r):
        value, qualifier = data_for(facts, rows[pick.horse], r.field, r.value)
        return PreviewReason(claim=r.claim, field=r.field, evidence=evidence(r, value, qualifier))

    picks = [
        PreviewPick(horse=pick.horse, modelRank=pick.model_rank, reasons=[to_reason(pick, r) for r in pick.reasons])
        for pick in result.preview.picks
    ]
    return RacePreviewResponse(status=result.status, picks=picks, summary=summary)
