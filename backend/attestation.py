from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Literal

TrustTier = Literal["attested", "cautious", "provisional", "blocked"]


@dataclass(frozen=True)
class GateResult:
    tier: TrustTier
    allow_forecast: bool
    reasons: list[str]


@dataclass(frozen=True)
class QueryArtifact:
    artifact_id: str
    created_at: str
    db_id: str
    semantic_version: str
    semantic_sha256: str
    dialect: str
    sql_sha256: str
    row_count: int
    result_sha256: str
    missing_buckets: int
    duplicate_grain_keys: int
    max_null_rate: float
    currencies: list[str]
    late_arrival_window: str | None
    gate: GateResult


def _sha256_canonical(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def evaluate_artifact_gate(
    *,
    is_semantic_compiled: bool,
    row_count: int,
    duplicate_grain_keys: int,
    currencies: set[str] | list[str],
    max_null_rate: float,
    missing_buckets: int,
    regime_break: bool,
) -> GateResult:
    currency_set = {c.strip().upper() for c in currencies if c and c.strip()}
    reasons: list[str] = []

    if row_count <= 0:
        return GateResult("blocked", False, ["empty_result_set"])
    if duplicate_grain_keys > 0:
        return GateResult("blocked", False, ["join_fanout_duplicate_grain"])
    if len(currency_set) > 1:
        return GateResult("blocked", False, ["mixed_currencies"])

    if not is_semantic_compiled:
        reasons.append("unattested_or_adhoc_source")
    if max_null_rate > 0.15:
        reasons.append("elevated_null_rate")
    if missing_buckets > 0:
        reasons.append("missing_time_buckets")
    if regime_break:
        reasons.append("regime_break_detected")

    if not is_semantic_compiled:
        return GateResult("provisional", False, reasons)
    if reasons:
        return GateResult("cautious", True, reasons)
    return GateResult("attested", True, [])


def build_query_artifact(
    *,
    db_id: str,
    dialect: str,
    sql_text: str,
    rows: list[dict[str, Any]],
    semantic_spec: dict[str, Any] | None,
    missing_buckets: int = 0,
    duplicate_grain_keys: int = 0,
    currencies: set[str] | list[str] | None = None,
    late_arrival_window: str | None = None,
    regime_break: bool = False,
) -> QueryArtifact:
    is_semantic = semantic_spec is not None
    semantic_version = str(semantic_spec.get("version", "adhoc")) if semantic_spec else "adhoc"
    semantic_sha = _sha256_canonical(semantic_spec) if semantic_spec else "none"
    sql_sha = hashlib.sha256(sql_text.strip().encode("utf-8")).hexdigest()
    result_sha = _sha256_canonical(rows)

    row_count = len(rows)
    if row_count == 0:
        max_null_rate = 1.0
    else:
        keys = list(rows[0].keys())
        null_rates = [
            sum(1 for r in rows if r.get(k) is None) / row_count for k in keys
        ]
        max_null_rate = max(null_rates) if null_rates else 0.0

    gate = evaluate_artifact_gate(
        is_semantic_compiled=is_semantic,
        row_count=row_count,
        duplicate_grain_keys=duplicate_grain_keys,
        currencies=currencies or [],
        max_null_rate=max_null_rate,
        missing_buckets=missing_buckets,
        regime_break=regime_break,
    )

    created_at = datetime.now(timezone.utc).isoformat()
    artifact_id = "art_" + _sha256_canonical([db_id, sql_sha, result_sha, created_at])[:16]

    return QueryArtifact(
        artifact_id=artifact_id,
        created_at=created_at,
        db_id=db_id,
        semantic_version=semantic_version,
        semantic_sha256=semantic_sha,
        dialect=dialect,
        sql_sha256=sql_sha,
        row_count=row_count,
        result_sha256=result_sha,
        missing_buckets=missing_buckets,
        duplicate_grain_keys=duplicate_grain_keys,
        max_null_rate=round(max_null_rate, 4),
        currencies=sorted({c.strip().upper() for c in (currencies or []) if c and c.strip()}),
        late_arrival_window=late_arrival_window,
        gate=gate,
    )


def artifact_to_dict(artifact: QueryArtifact) -> dict[str, Any]:
    return asdict(artifact)