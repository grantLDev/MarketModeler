/**
 * Types mirroring the FastAPI engine's payloads.
 *
 * Hand-written rather than generated: the surface is small and stable, and a
 * codegen step would add a toolchain for eight endpoints. These are the
 * canonical shapes for the UI — see backend/app/schemas.py for the source.
 */

export type Stage = 'universe' | 'signal' | 'combine' | 'execution';

export type ParamType =
  | 'number'
  | 'int'
  | 'select'
  | 'multiselect'
  | 'boolean'
  | 'range';

export interface ParamOption {
  value: string;
  label: string;
}

export interface ParamDef {
  key: string;
  label: string;
  type: ParamType;
  default: unknown;
  help: string;
  min: number | null;
  max: number | null;
  step: number | null;
  options: ParamOption[];
  unit: string | null;
}

export interface BlockDef {
  id: string;
  stage: Stage;
  label: string;
  summary: string;
  explanation: string;
  params: ParamDef[];
  plain_language: string;
  degrees_of_freedom: number;
  requires: string[];
}

/** A block placed on the canvas by the user. */
export interface BlockInstance {
  uid: string;
  block_id: string;
  params: Record<string, unknown>;
  weight: number;
  enabled: boolean;
}

export interface StrategyGraph {
  name: string;
  description?: string;
  blocks: BlockInstance[];
}

export interface DatasetStats {
  contracts: number;
  observations: number;
  tradable_observations: number;
  resolved_contracts: number;
  contracts_with_paths: number;
  venues: Record<string, number>;
  categories: { venue: string; category: string; contracts: number }[];
  date_range: { start: string | null; end: string | null };
  sources: { source_dataset: string; contracts: number }[];
}

export interface Explanation {
  name: string;
  headline: string;
  universe: string;
  signals: string;
  execution: string;
  thesis: string;
  cautions: string[];
  degrees_of_freedom: number;
  signal_count: number;
  filter_count: number;
  universe_stats: Record<string, unknown>;
}

export interface FunnelStep {
  stage: string;
  detail: string;
  contracts: number;
  rows: number;
  removed?: number;
}

export interface ExplainResponse {
  explanation: Explanation;
  universe_preview: {
    funnel: FunnelStep[];
    stats: {
      eligible_contracts: number;
      eligible_observations: number;
      resolved_contracts?: number;
      venues?: Record<string, number>;
      top_categories?: Record<string, number>;
      median_days_to_resolution?: number | null;
    };
  };
}

export interface Warning {
  level: 'error' | 'warning' | 'info';
  code: string;
  title: string;
  detail: string;
  [key: string]: unknown;
}

export interface BreakdownRow {
  trades: number;
  win_rate: number;
  total_pnl: number;
  avg_return_pct: number;
  share_of_pnl: number;
  [key: string]: unknown;
}

export interface Fold {
  fold: number;
  start: string | null;
  end: string | null;
  trades: number;
  win_rate: number;
  total_pnl: number;
  avg_return_pct: number;
  profitable: boolean;
}

export interface CoreStats {
  trade_count: number;
  win_rate?: number;
  total_pnl?: number;
  total_staked?: number;
  return_on_stake?: number | null;
  avg_return_pct?: number;
  median_return_pct?: number;
  return_std?: number | null;
  sharpe_per_trade?: number | null;
  max_drawdown?: number;
  max_drawdown_pct?: number | null;
  best_trade?: number;
  worst_trade?: number;
  avg_win?: number | null;
  avg_loss?: number | null;
  profit_factor?: number | null;
  unique_contracts?: number;
}

export interface BaselineEntry {
  label: string;
  trade_count: number;
  win_rate?: number;
  avg_return_pct?: number;
  median_return_pct?: number;
  total_pnl?: number;
  strategy_edge: number | null;
  beaten: boolean;
  /** Mean is positive while the median trade loses — a few longshots carry it. */
  outlier_driven?: boolean;
}

export interface Summary extends CoreStats {
  empty_reason?: string;
  warnings: Warning[];
  plan_warnings: string[];
  by_category: BreakdownRow[];
  by_venue: BreakdownRow[];
  by_side: BreakdownRow[];
  by_time_to_resolution?: BreakdownRow[];
  by_entry_price?: BreakdownRow[];
  by_period?: BreakdownRow[];
  equity_curve: { index: number; ts: string | null; equity: number; pnl: number }[];
  walk_forward: {
    available: boolean;
    reason?: string;
    folds?: Fold[];
    profitable_folds?: number;
    total_folds?: number;
    consistency?: number;
    return_dispersion?: number | null;
  };
  sample_split: {
    available: boolean;
    reason?: string;
    in_sample?: CoreStats;
    out_of_sample?: CoreStats;
    degradation?: number | null;
    split_ts?: string | null;
    in_sample_fraction?: number;
  };
  baselines: Record<string, BaselineEntry> & {
    strategy_avg_return_pct?: number;
    beat_all?: boolean;
  };
}

export interface Trade {
  contract_id: number;
  contract_key: string;
  title: string;
  venue: string;
  category: string;
  ts: string;
  exit_ts: string | null;
  yes_price: number;
  exit_price: number;
  entry_cost: number;
  payoff: number;
  side: 'YES' | 'NO';
  stake: number;
  return_pct: number;
  pnl: number;
  won: boolean;
  days_to_resolution: number | null;
  exit_kind: string;
  [key: string]: unknown;
}

export interface Suggestion {
  priority: 'high' | 'medium' | 'low';
  title: string;
  detail: string;
  action: string;
  evidence: Record<string, unknown>;
}

export interface Health {
  score: number;
  verdict: string;
  errors: number;
  warnings: number;
}

export interface Diagnostics {
  funnel: FunnelStep[];
  evaluated_observations: number;
  signals_fired?: number;
  degrees_of_freedom: number;
  exit_rule: string;
  data_window?: { start: string | null; end: string | null };
}

export interface BacktestResult {
  plan_name: string;
  summary: Summary;
  diagnostics: Diagnostics;
  trades: Trade[];
  trades_truncated: boolean;
  trade_count: number;
  health: Health;
  suggestions: Suggestion[];
  explanation: Explanation;
}

/** Progress events streamed over SSE while a backtest runs. */
export interface ProgressEvent {
  stage: string;
  message?: string;
  contracts?: number;
  observations?: number;
  evaluated?: number;
  fired?: number;
  funnel?: FunnelStep[];
  index?: number;
  total?: number;
  ts?: string;
  venue?: string;
  category?: string;
  side?: string;
  entry?: number;
  pnl?: number;
  equity?: number;
  title?: string;
  trades?: number;
  payload?: BacktestResult;
}
