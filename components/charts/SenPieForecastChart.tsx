"use client";

import React from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { AttestedForecastResponse, TrustTier } from "@/types/senpieForecast";

interface ChartRow {
  period: string;
  actual: number | null;
  forecastOverlay: number | null;
  bandRange: [number, number] | null;
  isForecast: boolean;
}

interface SenPieForecastChartProps {
  data: AttestedForecastResponse;
  showForecast: boolean;
  onToggleForecast: (next: boolean) => void;
}

const TIER_STYLES: Record<TrustTier, { label: string; className: string }> = {
  attested: {
    label: "Attested",
    className: "bg-emerald-950/70 text-emerald-300 border-emerald-700/60",
  },
  cautious: {
    label: "Cautious",
    className: "bg-amber-950/70 text-amber-300 border-amber-700/60",
  },
  provisional: {
    label: "Provisional",
    className: "bg-sky-950/70 text-sky-300 border-sky-700/60",
  },
  blocked: {
    label: "Blocked",
    className: "bg-rose-950/70 text-rose-300 border-rose-700/60",
  },
};

const FALLBACK_TIER_STYLE = {
  label: "Unverified",
  className: "bg-zinc-900 text-zinc-300 border-zinc-700",
};

function toFiniteNumber(val: unknown): number | null {
  if (val === null || val === undefined || val === "") return null;
  const num = Number(val);
  return Number.isFinite(num) ? num : null;
}

export function SenPieForecastChart({
  data,
  showForecast,
  onToggleForecast,
}: SenPieForecastChartProps) {
  if (!data || typeof data !== "object") {
    return null;
  }

  const rawTier = data?.tier as string | undefined;
  const badge =
    rawTier && rawTier in TIER_STYLES
      ? TIER_STYLES[rawTier as TrustTier]
      : {
          ...FALLBACK_TIER_STYLE,
          label: rawTier ? String(rawTier) : FALLBACK_TIER_STYLE.label,
        };

  const allowForecast = Boolean(data.allow_forecast);
  const rawPoints = Array.isArray(data.forecast?.points) ? data.forecast.points : [];

  const rows: ChartRow[] = rawPoints
    .filter((pt): pt is NonNullable<typeof pt> => Boolean(pt && typeof pt === "object"))
    .map((pt) => {
      const isForecast = Boolean(pt.is_forecast);
      const actualNum = toFiniteNumber(pt.actual);
      const forecastNum = toFiniteNumber(pt.forecast);
      const p10Num = toFiniteNumber(pt.p10);
      const p90Num = toFiniteNumber(pt.p90);
      const canOverlay = showForecast && allowForecast && isForecast && forecastNum !== null;

      return {
        period: String(pt.period ?? ""),
        actual: isForecast ? null : actualNum,
        forecastOverlay: canOverlay ? forecastNum : null,
        bandRange:
          canOverlay && p10Num !== null && p90Num !== null ? [p10Num, p90Num] : null,
        isForecast,
      };
    });

  const forecastMeta = data.forecast;
  const reasons = Array.isArray(data.reasons) ? data.reasons.map(String) : [];
  const metaReasons = Array.isArray(forecastMeta?.reasons)
    ? forecastMeta.reasons.map(String)
    : [];
  const allReasons = [...reasons, ...metaReasons];

  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-950 p-4 text-zinc-100">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`rounded-md border px-2 py-0.5 text-xs font-medium ${badge.className}`}
          >
            {badge.label}
          </span>
          <span className="font-mono text-xs text-zinc-400">
            {String(data.artifact_id ?? "artifact")}
          </span>
          {forecastMeta && (
            <span className="text-xs text-zinc-300">
              {String(forecastMeta.winner ?? "model")} · {String(forecastMeta.grain ?? "month")} · sMAPE{" "}
              {toFiniteNumber(forecastMeta.smape) ?? 0}% · p10–p90 cov{" "}
              {Math.round((toFiniteNumber(forecastMeta.coverage_rate) ?? 0) * 100)}%
            </span>
          )}
        </div>

        <button
          type="button"
          disabled={!allowForecast}
          onClick={() => onToggleForecast(!showForecast)}
          className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1 text-xs font-medium text-zinc-200 transition hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {showForecast ? "Hide Forecast" : "Overlay Forecast"}
        </button>
      </div>

      {!allowForecast || rows.length === 0 ? (
        <div className="rounded-lg border border-zinc-800/80 bg-zinc-900/50 p-4 text-sm text-zinc-300">
          Forecast overlay withheld:{" "}
          {reasons.length > 0 ? reasons.join(", ") : "gate check failed"}.
          SQL data grid remains the source of truth.
        </div>
      ) : (
        <div className="h-72 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={rows} margin={{ top: 8, right: 16, left: 4, bottom: 8 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#27272a" />
              <XAxis dataKey="period" tick={{ fill: "#a1a1aa", fontSize: 11 }} />
              <YAxis tick={{ fill: "#a1a1aa", fontSize: 11 }} />
              <Tooltip
                contentStyle={{
                  backgroundColor: "#09090b",
                  borderColor: "#3f3f46",
                  fontSize: 12,
                }}
              />
              <Area
                type="monotone"
                dataKey="bandRange"
                stroke="none"
                fill="#38bdf8"
                fillOpacity={0.16}
                connectNulls={false}
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="actual"
                name="SQL Actuals"
                stroke="#f4f4f5"
                strokeWidth={2}
                dot={false}
                connectNulls={false}
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="forecastOverlay"
                name="Forecast (p10-p90)"
                stroke="#38bdf8"
                strokeWidth={2}
                strokeDasharray="5 5"
                dot={{ r: 2.5 }}
                connectNulls={false}
                isAnimationActive={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      )}

      {allReasons.length > 0 && (
        <p className="mt-2 text-xs text-amber-300/90">
          Notes: {allReasons.join(" · ")}
        </p>
      )}
    </div>
  );
}