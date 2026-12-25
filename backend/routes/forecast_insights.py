from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Literal

import numpy as np
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.attestation import QueryArtifact, TrustTier
from backend.forecast import Grain, run_forecast_tournament
from backend.llm_router import choose_llm_route

router = APIRouter(prefix="/api/senpie", tags=["forecast-insights"])


class AttestedForecastRequest(BaseModel):
    artifact: QueryArtifact
    periods: list[str] = Field(min_length=1)
    values: list[float] = Field(min_length=1)
    grain: Grain = "month"
    horizon: int = Field(default=3, ge=1, le=12)
    use_log1p: bool = True
    event_flags: list[float] | None = None


class SpikeInsightRequest(BaseModel):
    artifact: QueryArtifact
    periods: list[str] = Field(min_length=1)
    values: list[float] = Field(min_length=1)
    grain: Grain = "month"
    groq_exhausted: bool = False
    attachment_base64: str | None = None
    attachment_mime_type: str | None = None


def _detect_anomalies(periods: list[str], values: list[float]) -> list[dict[str, Any]]:
    arr = np.asarray(values, dtype=float)
    if len(arr) < 4:
        return []
    deltas = np.diff(arr)
    scale = float(np.median(np.abs(deltas - np.median(deltas))) * 1.4826)
    if scale < 1e-9:
        scale = float(np.std(deltas)) or 1.0

    anomalies: list[dict[str, Any]] = []
    for idx, d in enumerate(deltas, start=1):
        z = float((d - np.median(deltas)) / scale)
        if abs(z) >= 2.5:
            anomalies.append(
                {
                    "period": periods[idx],
                    "direction": "spike" if d > 0 else "dip",
                    "delta": round(float(d), 4),
                    "z_score": round(z, 2),
                }
            )
    return anomalies


def _call_gemini_spike_triage(
    *,
    model: str,
    payload: dict[str, Any],
    attachment_base64: str | None,
    attachment_mime_type: str | None,
) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return {
            "mode": "deterministic_only",
            "hypotheses": [
                "Verify active WHERE filters, late-arrival cutoffs, and missing_buckets before attributing this move."
            ],
            "suggested_sql_checks": [
                "SELECT period, COUNT(*) AS rows, SUM(CASE WHEN metric IS NULL THEN 1 ELSE 0 END) AS nulls FROM target_table GROUP BY 1 ORDER BY 1 DESC LIMIT 12;"
            ],
        }

    parts: list[dict[str, Any]] = [
        {
            "text": (
                "You are a GenBI analyst triage helper. Given an attested SQL artifact summary, "
                "missing_buckets, regime_break info, and spike/dip deltas, return strict JSON with "
                "keys 'hypotheses' (list of strings labeled as hypotheses, never proven facts) and "
                "'suggested_sql_checks' (list of read-only SQL checks).\n"
                + json.dumps(payload)
            )
        }
    ]
    if attachment_base64 and attachment_mime_type:
        parts.append(
            {
                "inline_data": {
                    "mime_type": attachment_mime_type,
                    "data": attachment_base64,
                }
            }
        )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps({"contents": [{"parts": parts}]}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = json.loads(resp.read().decode("utf-8"))

    text = (
        raw.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "")
    )
    return {"mode": "gemini_json_triage", "raw_response": text}


@router.post("/forecast/attested")
def forecast_attested(req: AttestedForecastRequest) -> dict[str, Any]:
    if len(req.periods) != len(req.values):
        raise HTTPException(status_code=400, detail="periods and values must have equal length")

    gate = req.artifact.gate
    if gate.tier == "blocked" or not gate.allow_forecast:
        return {
            "artifact_id": req.artifact.artifact_id,
            "tier": gate.tier,
            "allow_forecast": False,
            "reasons": gate.reasons,
            "points": [],
        }

    out = run_forecast_tournament(
        periods=req.periods,
        values=req.values,
        grain=req.grain,
        horizon=req.horizon,
        use_log1p=req.use_log1p,
        base_tier=gate.tier,
        event_flags=req.event_flags,
    )
    return {
        "artifact_id": req.artifact.artifact_id,
        "semantic_sha256": req.artifact.semantic_sha256,
        "result_sha256": req.artifact.result_sha256,
        "allow_forecast": True,
        "forecast": out,
    }


@router.post("/insights/spikes")
def insights_spikes(req: SpikeInsightRequest) -> dict[str, Any]:
    if len(req.periods) != len(req.values):
        raise HTTPException(status_code=400, detail="periods and values must have equal length")

    has_attachment = bool(req.attachment_base64 and req.attachment_mime_type)
    route = choose_llm_route(
        has_user_attachments=has_attachment,
        groq_exhausted=req.groq_exhausted,
    )
    anomalies = _detect_anomalies(req.periods, req.values)

    compact_payload = {
        "artifact_id": req.artifact.artifact_id,
        "tier": req.artifact.gate.tier,
        "grain": req.grain,
        "missing_buckets": req.artifact.missing_buckets,
        "max_null_rate": req.artifact.max_null_rate,
        "late_arrival_window": req.artifact.late_arrival_window,
        "currencies": req.artifact.currencies,
        "anomalies": anomalies,
    }

    triage = _call_gemini_spike_triage(
        model=route.model,
        payload=compact_payload,
        attachment_base64=req.attachment_base64 if has_attachment else None,
        attachment_mime_type=req.attachment_mime_type if has_attachment else None,
    )

    return {
        "artifact_id": req.artifact.artifact_id,
        "route": route,
        "anomalies": anomalies,
        "triage": triage,
    }