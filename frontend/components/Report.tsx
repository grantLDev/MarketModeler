'use client';

/**
 * Post-backtest report.
 *
 * Ordered by what should change your mind fastest: the safeguard verdict
 * first, then headline performance, then the out-of-sample and walk-forward
 * evidence, then breakdowns, then the trade ledger that everything traces
 * back to.
 *
 * The verdict sits above the returns deliberately. A backtest with a great
 * return and a failed hold-out is worse than a mediocre one that survived,
 * and the layout should say so before the numbers seduce anyone.
 */

import { useState } from 'react';
import {
  cents,
  dateTime,
  num,
  pct,
  shortDate,
  signedPct,
  signedUsd,
  usd,
} from '@/lib/format';
import type { BacktestResult, BreakdownRow, CoreStats, Warning } from '@/lib/types';

const LEVEL_LABEL: Record<Warning['level'], string> = {
  error: 'Critical',
  warning: 'Caution',
  info: 'Note',
};

export function Report({ result }: { result: BacktestResult }) {
  const [tab, setTab] = useState<'evidence' | 'breakdown' | 'ledger'>('evidence');
  const { summary, health, suggestions, diagnostics } = result;

  if (!summary.trade_count) {
    return (
      <div className="report">
        <section className="panel verdict verdict-error">
          <div className="verdict-main">
            <span className="label">Result</span>
            <p className="h1">No trades were opened</p>
            <p className="prose">{summary.empty_reason}</p>
          </div>
        </section>
        <WarningList warnings={summary.warnings} />
      </div>
    );
  }

  const verdictTone =
    health.errors > 0 ? 'error' : health.warnings > 2 ? 'warn' : 'ok';

  return (
    <div className="report">
      <section className={`panel verdict verdict-${verdictTone} rise`}>
        <div className="verdict-main">
          <span className="label">Safeguard verdict</span>
          <p className="display verdict-word">{health.verdict}</p>
          <p className="prose">
            {health.errors > 0
              ? `${health.errors} critical ${
                  health.errors === 1 ? 'issue' : 'issues'
                } would need resolving before this result means anything.`
              : health.warnings > 0
                ? `${health.warnings} caution${
                    health.warnings === 1 ? '' : 's'
                  } to weigh before trusting these numbers.`
                : 'Passed every safeguard check that could be run on this sample.'}
          </p>
        </div>
        <div className="verdict-score">
          <span className="label">Confidence</span>
          <span className="verdict-number num">{health.score}</span>
          <span className="label">/ 100</span>
        </div>
      </section>

      <section className="headline-grid">
        <Metric
          label="Net P&amp;L"
          value={signedUsd(summary.total_pnl)}
          tone={(summary.total_pnl ?? 0) >= 0 ? 'pos' : 'neg'}
          foot={`on ${usd(summary.total_staked)} staked`}
        />
        <Metric
          label="Return on stake"
          value={signedPct(summary.return_on_stake, 2)}
          tone={(summary.return_on_stake ?? 0) >= 0 ? 'pos' : 'neg'}
          foot={`${signedPct(summary.avg_return_pct, 2)} per trade`}
        />
        <Metric
          label="Win rate"
          value={pct(summary.win_rate)}
          foot={`${num(summary.trade_count)} trades · ${num(
            summary.unique_contracts,
          )} contracts`}
        />
        <Metric
          label="Max drawdown"
          value={usd(summary.max_drawdown)}
          tone="neg"
          foot={
            summary.profit_factor
              ? `profit factor ${summary.profit_factor.toFixed(2)}`
              : 'no losing trades'
          }
        />
      </section>

      <nav className="tabs" role="tablist">
        {(
          [
            ['evidence', 'Evidence'],
            ['breakdown', 'Breakdowns'],
            ['ledger', 'Trade ledger'],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            role="tab"
            aria-selected={tab === id}
            className={`tab ${tab === id ? 'tab-on' : ''}`}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </nav>

      {tab === 'evidence' && (
        <div className="report-stack">
          <WarningList warnings={summary.warnings} />
          <Holdout summary={summary} />
          <WalkForward summary={summary} />
          <Baselines summary={summary} />
          <Suggestions suggestions={suggestions} />
        </div>
      )}

      {tab === 'breakdown' && (
        <div className="report-stack">
          <Breakdown
            title="By time to resolution"
            note="Where the edge sits relative to settlement — usually the most actionable split."
            rows={summary.by_time_to_resolution ?? []}
            keyName="bucket"
          />
          <Breakdown
            title="By category"
            rows={summary.by_category}
            keyName="category"
          />
          <Breakdown
            title="By entry price"
            rows={summary.by_entry_price ?? []}
            keyName="bucket"
          />
          <Breakdown title="By venue" rows={summary.by_venue} keyName="venue" />
          <Breakdown title="By side" rows={summary.by_side} keyName="side" />
          <Breakdown title="By period" rows={summary.by_period ?? []} keyName="period" />
        </div>
      )}

      {tab === 'ledger' && <Ledger result={result} />}

      <footer className="report-foot">
        <span className="label">
          {diagnostics.evaluated_observations.toLocaleString()} decision points evaluated ·{' '}
          {diagnostics.degrees_of_freedom} tunable parameters · exit via{' '}
          {diagnostics.exit_rule}
          {diagnostics.data_window?.start
            ? ` · ${shortDate(diagnostics.data_window.start)} → ${shortDate(
                diagnostics.data_window.end,
              )}`
            : ''}
        </span>
      </footer>
    </div>
  );
}

function Metric({
  label,
  value,
  foot,
  tone,
}: {
  label: string;
  value: string;
  foot?: string;
  tone?: string;
}) {
  return (
    <div className="panel metric rise">
      <span className="label">{label}</span>
      <span className={`metric-value num ${tone ?? ''}`}>{value}</span>
      {foot && <span className="metric-foot">{foot}</span>}
    </div>
  );
}

function WarningList({ warnings }: { warnings: Warning[] }) {
  if (!warnings.length) {
    return (
      <section className="panel">
        <div className="panel-head">
          <span className="label">Safeguards</span>
        </div>
        <div className="warn-clean prose">
          Nothing tripped. That is not proof the model works — only that this run
          avoided the failure modes these checks can see.
        </div>
      </section>
    );
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <span className="label">Safeguards</span>
        <span className="label num">{warnings.length}</span>
      </div>
      <div className="warn-list">
        {warnings.map((warning, index) => (
          <article key={`${warning.code}-${index}`} className={`warn warn-${warning.level}`}>
            <header className="warn-head">
              <span className="warn-level">{LEVEL_LABEL[warning.level]}</span>
              <h4 className="warn-title">{warning.title}</h4>
            </header>
            <p className="prose warn-detail">{warning.detail}</p>
          </article>
        ))}
      </div>
    </section>
  );
}

function Holdout({ summary }: { summary: BacktestResult['summary'] }) {
  const split = summary.sample_split;
  return (
    <section className="panel">
      <div className="panel-head">
        <span className="label">In-sample vs out-of-sample</span>
        {split.available && split.split_ts && (
          <span className="label num">split at {shortDate(split.split_ts)}</span>
        )}
      </div>
      <div className="split-body">
        {!split.available ? (
          <p className="prose">{split.reason}</p>
        ) : (
          <>
            <p className="prose split-note">
              The hold-out is chronological, never random — a random split would let
              later trades inform the earlier period.
            </p>
            <div className="split-grid">
              <SplitCard
                title="In sample"
                fraction={split.in_sample_fraction}
                stats={split.in_sample}
              />
              <SplitCard title="Out of sample" stats={split.out_of_sample} />
            </div>
          </>
        )}
      </div>
    </section>
  );
}

function SplitCard({
  title,
  stats,
  fraction,
}: {
  title: string;
  stats?: CoreStats;
  fraction?: number;
}) {
  if (!stats) return null;
  return (
    <div className="split-card">
      <span className="label">
        {title}
        {fraction ? ` · first ${Math.round(fraction * 100)}%` : ''}
      </span>
      <div className="split-rows">
        <Row label="Trades" value={num(stats.trade_count)} />
        <Row label="Win rate" value={pct(stats.win_rate)} />
        <Row
          label="Avg return"
          value={signedPct(stats.avg_return_pct, 2)}
          tone={(stats.avg_return_pct ?? 0) >= 0 ? 'pos' : 'neg'}
        />
        <Row
          label="P&amp;L"
          value={signedUsd(stats.total_pnl)}
          tone={(stats.total_pnl ?? 0) >= 0 ? 'pos' : 'neg'}
        />
      </div>
    </div>
  );
}

function WalkForward({ summary }: { summary: BacktestResult['summary'] }) {
  const validation = summary.walk_forward;
  return (
    <section className="panel">
      <div className="panel-head">
        <span className="label">Walk-forward validation</span>
        {validation.available && (
          <span className="label num">
            {validation.profitable_folds}/{validation.total_folds} profitable
          </span>
        )}
      </div>
      <div className="fold-body">
        {!validation.available ? (
          <p className="prose">{validation.reason}</p>
        ) : (
          <>
            <p className="prose split-note">
              The timeline is cut into consecutive blocks and each is scored on its
              own. A durable edge shows up in most of them.
            </p>
            <div className="fold-grid">
              {validation.folds?.map((fold) => (
                <div
                  key={fold.fold}
                  className={`fold ${fold.profitable ? 'fold-up' : 'fold-down'}`}
                >
                  <span className="label">Period {fold.fold}</span>
                  <span className={`fold-value num ${fold.profitable ? 'pos' : 'neg'}`}>
                    {signedPct(fold.avg_return_pct, 2)}
                  </span>
                  <span className="fold-meta num">{fold.trades} trades</span>
                  <span className="fold-meta">{shortDate(fold.start)}</span>
                </div>
              ))}
            </div>
          </>
        )}
      </div>
    </section>
  );
}

function Baselines({ summary }: { summary: BacktestResult['summary'] }) {
  const entries = Object.entries(summary.baselines).filter(
    ([, value]) => typeof value === 'object' && value !== null && 'label' in value,
  ) as [string, NonNullable<BacktestResult['summary']['baselines'][string]>][];

  return (
    <section className="panel">
      <div className="panel-head">
        <span className="label">Against naive baselines</span>
        <span className="label num">
          {signedPct(summary.baselines.strategy_avg_return_pct, 2)} strategy
        </span>
      </div>
      <div className="baseline-body">
        <p className="prose split-note">
          Each baseline trades the same contracts over the same period with the same
          costs, so the difference is down to signal selection alone.
        </p>
        <table className="table">
          <thead>
            <tr>
              <th>Baseline</th>
              <th className="right">Trades</th>
              <th className="right">Avg return</th>
              <th className="right">Median</th>
              <th className="right">Your edge</th>
              <th className="right">Beaten</th>
            </tr>
          </thead>
          <tbody>
            {entries.map(([code, entry]) => (
              <tr key={code}>
                <td>
                  {entry.label}
                  {entry.outlier_driven && (
                    <span className="baseline-flag" title="Mean carried by a few outsized winners">
                      skewed
                    </span>
                  )}
                </td>
                <td className="right num">{num(entry.trade_count)}</td>
                <td className="right num">{signedPct(entry.avg_return_pct, 2)}</td>
                <td className="right num">{signedPct(entry.median_return_pct, 2)}</td>
                <td
                  className={`right num ${
                    (entry.strategy_edge ?? 0) >= 0 ? 'pos' : 'neg'
                  }`}
                >
                  {signedPct(entry.strategy_edge, 2)}
                </td>
                <td className={`right ${entry.beaten ? 'pos' : 'neg'}`}>
                  {entry.beaten ? 'yes' : 'no'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Suggestions({ suggestions }: { suggestions: BacktestResult['suggestions'] }) {
  if (!suggestions.length) return null;
  return (
    <section className="panel">
      <div className="panel-head">
        <span className="label">What to try next</span>
        <span className="label num">{suggestions.length}</span>
      </div>
      <div className="suggest-list">
        {suggestions.map((suggestion, index) => (
          <article key={index} className={`suggest suggest-${suggestion.priority}`}>
            <header className="suggest-head">
              <span className="suggest-priority">{suggestion.priority}</span>
              <h4 className="suggest-title">{suggestion.title}</h4>
            </header>
            <p className="prose">{suggestion.detail}</p>
          </article>
        ))}
      </div>
    </section>
  );
}

function Breakdown({
  title,
  rows,
  keyName,
  note,
}: {
  title: string;
  rows: BreakdownRow[];
  keyName: string;
  note?: string;
}) {
  if (!rows.length) return null;
  return (
    <section className="panel">
      <div className="panel-head">
        <span className="label">{title}</span>
      </div>
      <div className="breakdown-body">
        {note && <p className="prose split-note">{note}</p>}
        <table className="table">
          <thead>
            <tr>
              <th>{keyName}</th>
              <th className="right">Trades</th>
              <th className="right">Win rate</th>
              <th className="right">Avg return</th>
              <th className="right">P&amp;L</th>
              <th className="right">Share</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                <td>{String(row[keyName])}</td>
                <td className="right num">{num(row.trades)}</td>
                <td className="right num">{pct(row.win_rate)}</td>
                <td
                  className={`right num ${row.avg_return_pct >= 0 ? 'pos' : 'neg'}`}
                >
                  {signedPct(row.avg_return_pct, 2)}
                </td>
                <td className={`right num ${row.total_pnl >= 0 ? 'pos' : 'neg'}`}>
                  {signedUsd(row.total_pnl)}
                </td>
                <td className="right">
                  <span className="share-bar" aria-hidden>
                    <span
                      className="share-fill"
                      style={{ width: `${Math.round(row.share_of_pnl * 100)}%` }}
                    />
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Ledger({ result }: { result: BacktestResult }) {
  return (
    <section className="panel">
      <div className="panel-head">
        <span className="label">Trade ledger</span>
        <span className="label num">
          {result.trades_truncated
            ? `${result.trades.length} of ${num(result.trade_count)} (largest by impact)`
            : `${num(result.trade_count)} trades`}
        </span>
      </div>
      <div className="ledger-body">
        <p className="prose split-note">
          Every number above traces back to these rows. Each one names the contract,
          the price you would have paid, and what it settled or exited at.
        </p>
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th>Entry</th>
                <th>Contract</th>
                <th>Venue</th>
                <th>Side</th>
                <th className="right">Entry px</th>
                <th className="right">Exit px</th>
                <th className="right">Return</th>
                <th className="right">P&amp;L</th>
              </tr>
            </thead>
            <tbody>
              {result.trades.map((trade, index) => (
                <tr key={`${trade.contract_id}-${index}`}>
                  <td className="num nowrap">{dateTime(trade.ts)}</td>
                  <td className="ledger-title" title={trade.title}>
                    {trade.title || trade.contract_key}
                  </td>
                  <td>{trade.venue}</td>
                  <td className={trade.side === 'YES' ? 'pos' : 'neg'}>{trade.side}</td>
                  <td className="right num">{cents(trade.yes_price)}</td>
                  <td className="right num">{cents(trade.exit_price)}</td>
                  <td className={`right num ${trade.return_pct >= 0 ? 'pos' : 'neg'}`}>
                    {signedPct(trade.return_pct, 1)}
                  </td>
                  <td className={`right num ${trade.pnl >= 0 ? 'pos' : 'neg'}`}>
                    {signedUsd(trade.pnl, 2)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

function Row({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className="split-row">
      <span className="split-row-label">{label}</span>
      <span className={`num ${tone ?? ''}`}>{value}</span>
    </div>
  );
}
