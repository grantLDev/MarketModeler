'use client';

/**
 * Pre-backtest brief.
 *
 * Reads back the assembled model in prose before anything runs, plus what the
 * universe filters actually leave to trade. The point is that you should be
 * able to catch "that isn't what I meant" here, not after a run.
 */

import { num } from '@/lib/format';
import type { ExplainResponse } from '@/lib/types';

export function Brief({
  data,
  error,
  loading,
}: {
  data: ExplainResponse | null;
  error: string | null;
  loading: boolean;
}) {
  if (error) {
    return (
      <div className="panel brief">
        <div className="panel-head">
          <span className="label" style={{ color: 'var(--crimson-bright)' }}>
            Model incomplete
          </span>
        </div>
        <div className="brief-body">
          <p className="prose">{error}</p>
        </div>
      </div>
    );
  }

  if (loading || !data) {
    return (
      <div className="panel brief">
        <div className="panel-head">
          <span className="label">Reading your model</span>
        </div>
        <div className="brief-body">
          <p className="prose runviz-waiting">Parsing blocks…</p>
        </div>
      </div>
    );
  }

  const { explanation, universe_preview } = data;
  const stats = universe_preview.stats;

  return (
    <div className="panel brief fade">
      <div className="panel-head">
        <span className="label">Before you run</span>
        <span className="label num">{explanation.degrees_of_freedom} tunable params</span>
      </div>

      <div className="brief-body">
        <p className="brief-headline h1">{explanation.headline}</p>

        <div className="brief-section">
          <span className="label">Universe</span>
          <p className="prose">{explanation.universe}</p>
        </div>

        <div className="brief-section">
          <span className="label">Entry rule</span>
          <p className="prose">{explanation.signals}</p>
        </div>

        <div className="brief-section">
          <span className="label">Exit &amp; sizing</span>
          <p className="prose">{explanation.execution}</p>
        </div>

        <div className="brief-thesis">
          <span className="label">The bet you are making</span>
          <p className="prose">{explanation.thesis}</p>
        </div>

        <div className="brief-stats">
          <Stat label="Eligible contracts" value={num(stats.eligible_contracts)} />
          <Stat label="Decision points" value={num(stats.eligible_observations)} />
          <Stat
            label="With known outcome"
            value={num(stats.resolved_contracts ?? 0)}
          />
          <Stat
            label="Median days to settle"
            value={
              stats.median_days_to_resolution != null
                ? stats.median_days_to_resolution.toFixed(1)
                : '—'
            }
          />
        </div>

        {explanation.cautions.length > 0 && (
          <div className="brief-cautions">
            <span className="label" style={{ color: 'var(--gold-dim)' }}>
              Worth knowing first
            </span>
            <ul className="caution-list">
              {explanation.cautions.map((caution, index) => (
                <li key={index} className="prose caution-item">
                  {caution}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="brief-stat">
      <span className="label">{label}</span>
      <span className="brief-stat-value num">{value}</span>
    </div>
  );
}
