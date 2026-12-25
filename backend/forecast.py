from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from statsmodels.tsa.holtwinters import ExponentialSmoothing

Grain = Literal["iso_week", "month", "quarter"]
ForecastTier = Literal["attested", "cautious", "provisional", "blocked"]


@dataclass
class ForecastPoint:
    period: str
    actual: float | None
    forecast: float
    p10: float
    p90: float
    is_forecast: bool


@dataclass
class ForecastOutput:
    tier: ForecastTier
    grain: Grain
    winner: str
    beat_baselines: bool
    regime_break_index: int | None
    smape: float
    mae: float
    rmse: float
    coverage_rate: float
    points: list[ForecastPoint]
    reasons: list[str]


def detect_regime_break(values: np.ndarray, min_segment: int = 4) -> int | None:
    """Lightweight mean-shift detector using max standardized two-sample difference."""
    n = len(values)
    if n < min_segment * 2:
        return None
    best_idx: int | None = None
    best_score = 0.0
    total_std = float(np.std(values))
    if total_std == 0.0:
        return None

    for idx in range(min_segment, n - min_segment + 1):
        left, right = values[:idx], values[idx:]
        diff = abs(float(np.mean(right)) - float(np.mean(left)))
        scale = np.sqrt((1.0 / len(left)) + (1.0 / len(right))) * total_std
        score = diff / max(scale, 1e-9)
        if score > best_score:
            best_score = score
            best_idx = idx

    return best_idx if best_score >= 3.2 else None


def _smape(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    denom = np.abs(y_true) + np.abs(y_pred)
    mask = denom > 1e-9
    if not np.any(mask):
        return 0.0
    return float(np.mean(200.0 * np.abs(y_true[mask] - y_pred[mask]) / denom[mask]))


def _mae(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    return float(np.mean(np.abs(y_true - y_pred)))


def _rmse(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    return float(np.sqrt(np.mean((y_true - y_pred) ** 2)))


def _drift_rolling_median_predict(train: np.ndarray, horizon: int) -> np.ndarray:
    window = train[-min(len(train), 4) :]
    base = float(np.median(window))
    if len(train) >= 2:
        slope = (float(train[-1]) - float(train[0])) / max(len(train) - 1, 1)
    else:
        slope = 0.0
    return np.array([base + slope * (h + 1) for h in range(horizon)], dtype=float)


def _seasonal_naive_predict(train: np.ndarray, season_len: int, horizon: int) -> np.ndarray:
    if len(train) >= season_len and season_len > 1:
        cycle = train[-season_len:]
        return np.array([float(cycle[h % season_len]) for h in range(horizon)], dtype=float)
    return np.repeat(float(train[-1]), horizon)


def _ridge_calendar_predict(train: np.ndarray, horizon: int) -> np.ndarray:
    n = len(train)
    if n < 6:
        return np.repeat(float(np.median(train)), horizon)

    t = np.arange(n, dtype=float)
    X = np.column_stack(
        [
            t,
            np.sin(2.0 * np.pi * t / 12.0),
            np.cos(2.0 * np.pi * t / 12.0),
        ]
    )
    model = Ridge(alpha=1.0)
    model.fit(X, train)

    t_fut = np.arange(n, n + horizon, dtype=float)
    X_fut = np.column_stack(
        [
            t_fut,
            np.sin(2.0 * np.pi * t_fut / 12.0),
            np.cos(2.0 * np.pi * t_fut / 12.0),
        ]
    )
    return model.predict(X_fut).astype(float)


def _holt_winters_predict(train: np.ndarray, season_len: int, horizon: int) -> np.ndarray:
    if len(train) >= 2 * season_len and season_len in (4, 12):
        try:
            fit = ExponentialSmoothing(
                train,
                trend="add",
                seasonal="add",
                seasonal_periods=season_len,
                initialization_method="estimated",
            ).fit(optimized=True)
            return np.asarray(fit.forecast(horizon), dtype=float)
        except Exception:
            pass

    if len(train) >= 6:
        try:
            fit = ExponentialSmoothing(
                train,
                trend="add",
                seasonal=None,
                initialization_method="estimated",
            ).fit(optimized=True)
            return np.asarray(fit.forecast(horizon), dtype=float)
        except Exception:
            pass

    return _seasonal_naive_predict(train, season_len, horizon)


def _predict_model(name: str, train: np.ndarray, season_len: int, horizon: int) -> np.ndarray:
    if name == "seasonal_naive":
        return _seasonal_naive_predict(train, season_len, horizon)
    if name == "holt_winters":
        return _holt_winters_predict(train, season_len, horizon)
    if name == "ridge_calendar":
        return _ridge_calendar_predict(train, horizon)
    raise ValueError(f"Unknown model: {name}")


def run_forecast_tournament(
    *,
    periods: list[str],
    values: list[float],
    grain: Grain = "month",
    horizon: int = 3,
    use_log1p: bool = True,
    base_tier: ForecastTier = "attested",
    event_flags: list[float] | None = None,
) -> ForecastOutput:
    if base_tier == "blocked" or len(values) < 4:
        return ForecastOutput(
            tier="blocked",
            grain=grain,
            winner="none",
            beat_baselines=False,
            regime_break_index=None,
            smape=0.0,
            mae=0.0,
            rmse=0.0,
            coverage_rate=0.0,
            points=[],
            reasons=["insufficient_history_or_blocked_gate"],
        )

    arr = np.asarray(values, dtype=float)
    can_log = use_log1p and bool(np.all(arr >= 0.0))
    work = np.log1p(arr) if can_log else arr.copy()

    season_map: dict[Grain, int] = {"iso_week": 52, "month": 12, "quarter": 4}
    season_len = season_map[grain]

    break_idx = detect_regime_break(work)
    fit_series = work[break_idx:] if (break_idx is not None and len(work) - break_idx >= 8) else work

    candidates = ["seasonal_naive", "holt_winters", "ridge_calendar"]
    val_len = min(max(2, len(fit_series) // 5), 6)
    min_train = 4

    scores: dict[str, list[float]] = {c: [] for c in candidates}
    baseline_errors: list[float] = []
    residuals: list[float] = []

    if len(fit_series) > min_train + 1:
        start_cut = max(min_train, len(fit_series) - val_len)
        for cut in range(start_cut, len(fit_series)):
            tr = fit_series[:cut]
            actual_next = fit_series[cut]
            base_pred = float(_drift_rolling_median_predict(tr, 1)[0])
            baseline_errors.append(abs(actual_next - base_pred))

            for c in candidates:
                pred = float(_predict_model(c, tr, season_len, 1)[0])
                scores[c].append(abs(actual_next - pred))

    if any(scores.values()):
        winner = min(candidates, key=lambda c: float(np.mean(scores[c])) if scores[c] else float("inf"))
        winner_mae = float(np.mean(scores[winner]))
        base_mae = float(np.mean(baseline_errors)) if baseline_errors else winner_mae
        beat_baselines = winner_mae <= base_mae * 1.02
    else:
        winner = "seasonal_naive"
        beat_baselines = False

    # Rolling 1-step residuals for empirical p10-p90 intervals
    for i in range(min_train, len(fit_series)):
        pred_i = float(_predict_model(winner, fit_series[:i], season_len, 1)[0])
        residuals.append(float(fit_series[i] - pred_i))

    res_arr = np.asarray(residuals, dtype=float) if residuals else np.array([0.0])
    q10 = float(np.percentile(res_arr, 10))
    q90 = float(np.percentile(res_arr, 90))
    coverage_rate = float(np.mean((res_arr >= q10) & (res_arr <= q90)))

    # Refit winner on active series and forecast
    fut_work = _predict_model(winner, fit_series, season_len, horizon)
    if event_flags and len(event_flags) >= horizon:
        fut_work = fut_work + np.asarray(event_flags[:horizon], dtype=float)

    # Keep empirical quantiles symmetric/containing around the point forecast on
    # small/cold-start samples where all observed residuals share one sign.
    q10_bound = min(q10, 0.0)
    q90_bound = max(q90, 0.0)
    fut_p10_work = np.minimum(fut_work + q10_bound, fut_work)
    fut_p90_work = np.maximum(fut_work + q90_bound, fut_work)

    def _inv(x: np.ndarray) -> np.ndarray:
        if can_log:
            return np.maximum(0.0, np.expm1(x))
        return x

    fut_vals = _inv(fut_work)
    fut_p10 = np.minimum(_inv(fut_p10_work), fut_vals)
    fut_p90 = np.maximum(_inv(fut_p90_work), fut_vals)

    # Backtest summary metrics on tail
    tail_n = min(len(work), max(2, val_len))
    tail_actual = arr[-tail_n:]
    tail_pred = _inv(np.clip(work[-tail_n:] - res_arr[-tail_n:], 0.0 if can_log else -np.inf, np.inf))

    reasons: list[str] = []
    tier: ForecastTier = base_tier
    if break_idx is not None:
        reasons.append(f"regime_break_at_{periods[break_idx]}")
        if tier == "attested":
            tier = "cautious"
    if not beat_baselines:
        reasons.append("did_not_beat_drift_median_baseline")
        if tier == "attested":
            tier = "cautious"

    points: list[ForecastPoint] = []
    for i, (p, v) in enumerate(zip(periods, arr)):
        points.append(
            ForecastPoint(
                period=p,
                actual=float(v),
                forecast=float(v),
                p10=float(v),
                p90=float(v),
                is_forecast=False,
            )
        )
    for h in range(horizon):
        p_val = float(fut_vals[h])
        p10_val = min(float(fut_p10[h]), p_val)
        p90_val = max(float(fut_p90[h]), p_val)
        points.append(
            ForecastPoint(
                period=f"{periods[-1]}+f{h + 1}",
                actual=None,
                forecast=p_val,
                p10=p10_val,
                p90=p90_val,
                is_forecast=True,
            )
        )

    return ForecastOutput(
        tier=tier,
        grain=grain,
        winner=winner,
        beat_baselines=beat_baselines,
        regime_break_index=break_idx,
        smape=round(_smape(tail_actual, tail_pred), 2),
        mae=round(_mae(tail_actual, tail_pred), 2),
        rmse=round(_rmse(tail_actual, tail_pred), 2),
        coverage_rate=round(coverage_rate, 2),
        points=points,
        reasons=reasons,
    )