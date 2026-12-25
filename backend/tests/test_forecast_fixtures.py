import numpy as np

from backend.attestation import build_query_artifact
from backend.forecast import run_forecast_tournament


def _periods(n: int) -> list[str]:
    return [f"2024-{i + 1:02d}" for i in range(n)]


def test_five_fixtures_tournament_and_gates():
    rng = np.random.default_rng(42)

    fixtures = {
        "steady_trend": (100.0 + np.arange(30) * 3.5 + rng.normal(0, 2.0, 30)).tolist(),
        "seasonal_monthly": (
            200.0
            + 35.0 * np.sin(2 * np.pi * np.arange(36) / 12.0)
            + rng.normal(0, 5.0, 36)
        ).tolist(),
        "step_change": np.concatenate(
            [np.full(18, 120.0) + rng.normal(0, 3.0, 18), np.full(18, 260.0) + rng.normal(0, 4.0, 18)]
        ).tolist(),
        "sparse_cold_start": (50.0 + rng.normal(0, 4.0, 6)).tolist(),
        "zero_inflated": [0.0 if i % 3 == 0 else float(10 + (i % 5) * 4) for i in range(24)],
    }

    for name, series in fixtures.items():
        rows = [{"period": p, "metric": v, "currency": "USD"} for p, v in zip(_periods(len(series)), series)]
        artifact = build_query_artifact(
            db_id="pg_local",
            dialect="postgres",
            sql_text=f"SELECT period, metric FROM {name}",
            rows=rows,
            semantic_spec={"version": "sem_v1.0.0", "metric": name},
            currencies={"USD"},
        )
        assert artifact.gate.tier in ("attested", "cautious")

        out = run_forecast_tournament(
            periods=_periods(len(series)),
            values=series,
            grain="month",
            horizon=3,
            base_tier=artifact.gate.tier,
        )
        assert len(out.points) == len(series) + 3
        assert all(p.p10 <= p.forecast <= p.p90 for p in out.points if p.is_forecast)

    # Mixed currencies must fail closed into blocked gate
    blocked = build_query_artifact(
        db_id="pg_local",
        dialect="postgres",
        sql_text="SELECT 1",
        rows=[{"metric": 10}],
        semantic_spec={"version": "sem_v1.0.0"},
        currencies={"USD", "INR"},
    )
    assert blocked.gate.tier == "blocked"
    assert blocked.gate.allow_forecast is False