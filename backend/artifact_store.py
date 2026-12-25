from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.attestation import QueryArtifact, artifact_to_dict

_DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "senpie_artifacts.sqlite3"


class ArtifactStore:
    def __init__(self, db_path: str | Path = _DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS query_artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    db_id TEXT NOT NULL,
                    semantic_version TEXT NOT NULL,
                    semantic_sha256 TEXT NOT NULL,
                    sql_sha256 TEXT NOT NULL,
                    result_sha256 TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    allow_forecast INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS forecast_telemetry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    artifact_id TEXT NOT NULL,
                    grain TEXT NOT NULL,
                    winner TEXT NOT NULL,
                    beat_baselines INTEGER NOT NULL,
                    smape REAL NOT NULL,
                    mae REAL NOT NULL,
                    rmse REAL NOT NULL,
                    coverage_rate REAL NOT NULL,
                    regime_break_index INTEGER,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (artifact_id) REFERENCES query_artifacts(artifact_id)
                )
                """
            )

    def save_artifact(self, artifact: QueryArtifact) -> None:
        payload = artifact_to_dict(artifact)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO query_artifacts (
                    artifact_id, db_id, semantic_version, semantic_sha256,
                    sql_sha256, result_sha256, tier, allow_forecast,
                    created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact.artifact_id,
                    artifact.db_id,
                    artifact.semantic_version,
                    artifact.semantic_sha256,
                    artifact.sql_sha256,
                    artifact.result_sha256,
                    artifact.gate.tier,
                    1 if artifact.gate.allow_forecast else 0,
                    artifact.created_at,
                    json.dumps(payload, sort_keys=True),
                ),
            )

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM query_artifacts WHERE artifact_id = ?",
                (artifact_id,),
            ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def record_forecast_run(
        self,
        *,
        artifact_id: str,
        grain: str,
        winner: str,
        beat_baselines: bool,
        smape: float,
        mae: float,
        rmse: float,
        coverage_rate: float,
        regime_break_index: int | None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO forecast_telemetry (
                    artifact_id, grain, winner, beat_baselines,
                    smape, mae, rmse, coverage_rate, regime_break_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact_id,
                    grain,
                    winner,
                    1 if beat_baselines else 0,
                    smape,
                    mae,
                    rmse,
                    coverage_rate,
                    regime_break_index,
                ),
            )