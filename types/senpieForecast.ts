export type TrustTier = "attested" | "cautious" | "provisional" | "blocked";

export interface ForecastPoint {
  period: string;
  actual: number | null;
  forecast: number;
  p10: number;
  p90: number;
  is_forecast: boolean;
}

export interface AttestedForecastResponse {
  artifact_id: string;
  tier: TrustTier;
  allow_forecast: boolean;
  reasons: string[];
  forecast?: {
    grain: "iso_week" | "month" | "quarter";
    winner: string;
    beat_baselines: boolean;
    regime_break_index: number | null;
    smape: number;
    mae: number;
    rmse: number;
    coverage_rate: number;
    points: ForecastPoint[];
    reasons: string[];
  };
}