'use client';

/**
 * Live backtest visualization — the signature element.
 *
 * Three things happen at once while the engine works:
 *
 *  1. The **funnel** on the left fills in as universe filters are applied, so
 *     you watch the contract count fall stage by stage.
 *  2. The **tape** in the middle streams each evaluated trade as it is
 *     constructed, colour-coded by outcome.
 *  3. The **equity curve** draws itself on a canvas as trades accumulate.
 *
 * All three are driven by real progress events from the engine, not by a
 * timer. When the engine is slow the visualization is slow, which is the
 * honest behaviour.
 */

import { useEffect, useRef } from 'react';
import { signedUsd, cents } from '@/lib/format';
import type { FunnelStep, ProgressEvent } from '@/lib/types';

export interface RunState {
  stage: string;
  message: string;
  funnel: FunnelStep[];
  contracts: number;
  observations: number;
  evaluated: number;
  fired: number;
  tape: ProgressEvent[];
  curve: { index: number; equity: number }[];
}

export const emptyRun: RunState = {
  stage: 'idle',
  message: '',
  funnel: [],
  contracts: 0,
  observations: 0,
  evaluated: 0,
  fired: 0,
  tape: [],
  curve: [],
};

export function reduceRun(state: RunState, event: ProgressEvent): RunState {
  switch (event.stage) {
    case 'universe_done':
      return {
        ...state,
        stage: event.stage,
        message: event.message ?? '',
        funnel: event.funnel ?? [],
        contracts: event.contracts ?? 0,
        observations: event.observations ?? 0,
      };
    case 'signals_done':
      return {
        ...state,
        stage: event.stage,
        message: event.message ?? '',
        evaluated: event.evaluated ?? 0,
        fired: event.fired ?? 0,
      };
    case 'trade':
      return {
        ...state,
        stage: 'trade',
        tape: [...state.tape.slice(-40), event],
        curve: [...state.curve, { index: event.index ?? 0, equity: event.equity ?? 0 }],
      };
    default:
      return { ...state, stage: event.stage, message: event.message ?? state.message };
  }
}

const PHASES = [
  ['loading', 'Load'],
  ['universe', 'Universe'],
  ['feasibility', 'Feasibility'],
  ['features', 'Features'],
  ['signals', 'Signals'],
  ['trades', 'Trades'],
  ['metrics', 'Metrics'],
  ['validation', 'Walk-forward'],
  ['baselines', 'Baselines'],
  ['safeguards', 'Safeguards'],
] as const;

const PHASE_ORDER = PHASES.map(([id]) => id) as string[];

function phaseIndex(stage: string): number {
  if (stage === 'trade') return PHASE_ORDER.indexOf('trades');
  if (stage === 'universe_done') return PHASE_ORDER.indexOf('universe');
  if (stage === 'signals_done') return PHASE_ORDER.indexOf('signals');
  if (stage === 'done' || stage === 'result') return PHASE_ORDER.length;
  const index = PHASE_ORDER.indexOf(stage);
  return index === -1 ? 0 : index;
}

function EquityCanvas({ curve }: { curve: { index: number; equity: number }[] }) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const context = canvas.getContext('2d');
    if (!context) return;

    const ratio = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);

    const style = getComputedStyle(document.documentElement);
    const rule = style.getPropertyValue('--rule').trim() || '#262019';
    const gold = style.getPropertyValue('--gold').trim() || '#c9a227';
    const profit = style.getPropertyValue('--verdigris').trim() || '#4f8f7d';
    const loss = style.getPropertyValue('--crimson-bright').trim() || '#c94a42';

    // Grid
    context.strokeStyle = rule;
    context.lineWidth = 1;
    for (let i = 0; i <= 4; i += 1) {
      const y = (height / 4) * i + 0.5;
      context.beginPath();
      context.moveTo(0, y);
      context.lineTo(width, y);
      context.stroke();
    }

    if (curve.length < 2) return;

    const values = curve.map((point) => point.equity);
    const min = Math.min(0, ...values);
    const max = Math.max(0, ...values);
    const span = max - min || 1;
    const x = (i: number) => (i / (curve.length - 1)) * width;
    const y = (value: number) => height - ((value - min) / span) * height;

    // Zero line
    context.strokeStyle = rule;
    context.setLineDash([2, 3]);
    context.beginPath();
    context.moveTo(0, y(0));
    context.lineTo(width, y(0));
    context.stroke();
    context.setLineDash([]);

    // Fill under the curve, tinted by whether we end up or down
    const final = values[values.length - 1];
    const fill = context.createLinearGradient(0, 0, 0, height);
    const tint = final >= 0 ? profit : loss;
    fill.addColorStop(0, `${tint}44`);
    fill.addColorStop(1, `${tint}00`);
    context.beginPath();
    context.moveTo(0, y(0));
    curve.forEach((point, i) => context.lineTo(x(i), y(point.equity)));
    context.lineTo(width, y(0));
    context.closePath();
    context.fillStyle = fill;
    context.fill();

    // The curve itself
    context.beginPath();
    curve.forEach((point, i) => {
      if (i === 0) context.moveTo(x(i), y(point.equity));
      else context.lineTo(x(i), y(point.equity));
    });
    context.strokeStyle = tint;
    context.lineWidth = 1.5;
    context.stroke();

    // Leading marker
    const lastX = x(curve.length - 1);
    const lastY = y(final);
    context.fillStyle = gold;
    context.fillRect(lastX - 2, lastY - 2, 4, 4);
  }, [curve]);

  return <canvas ref={ref} className="equity-canvas" />;
}

export function RunVisualizer({ run }: { run: RunState }) {
  const active = phaseIndex(run.stage);
  const tapeRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    tapeRef.current?.scrollTo({ top: tapeRef.current.scrollHeight });
  }, [run.tape.length]);

  const first = run.funnel[0]?.contracts ?? 0;

  return (
    <div className="runviz">
      <div className="runviz-phases">
        {PHASES.map(([id, label], index) => (
          <div
            key={id}
            className={`phase ${index < active ? 'phase-done' : ''} ${
              index === active ? 'phase-active' : ''
            }`}
          >
            <span className="phase-dot" aria-hidden />
            <span className="phase-label">{label}</span>
          </div>
        ))}
      </div>

      <div className="runviz-grid">
        <section className="panel runviz-funnel">
          <div className="panel-head">
            <span className="label">Universe funnel</span>
            <span className="label num">{run.contracts.toLocaleString()} left</span>
          </div>
          <div className="funnel-body">
            {run.funnel.length === 0 && (
              <p className="prose runviz-waiting">Resolving the universe…</p>
            )}
            {run.funnel.map((step, index) => {
              const share = first > 0 ? step.contracts / first : 0;
              return (
                <div
                  key={`${step.stage}-${index}`}
                  className="funnel-row rise"
                  style={{ animationDelay: `${index * 45}ms` }}
                >
                  <div className="funnel-meta">
                    <span className="funnel-name">{step.stage}</span>
                    <span className="num funnel-count">
                      {step.contracts.toLocaleString()}
                      {step.removed ? (
                        <span className="funnel-removed"> −{step.removed.toLocaleString()}</span>
                      ) : null}
                    </span>
                  </div>
                  <div className="funnel-track">
                    <div
                      className="funnel-fill"
                      style={{ width: `${Math.max(share * 100, 1.5)}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        <section className="panel runviz-curve">
          <div className="panel-head">
            <span className="label">Equity, building</span>
            <span className="label num">
              {run.curve.length
                ? signedUsd(run.curve[run.curve.length - 1].equity)
                : '—'}
            </span>
          </div>
          <EquityCanvas curve={run.curve} />
          <div className="runviz-counters">
            <Counter label="Evaluated" value={run.evaluated} />
            <Counter label="Signals fired" value={run.fired} />
            <Counter label="Trades" value={run.curve.length} />
          </div>
        </section>

        <section className="panel runviz-tape">
          <div className="panel-head">
            <span className="label">Trade tape</span>
            <span className="label">{run.message}</span>
          </div>
          <div className="tape-body" ref={tapeRef}>
            {run.tape.length === 0 && (
              <p className="prose runviz-waiting">Waiting for the first position…</p>
            )}
            {run.tape.map((event) => (
              // Keyed by the engine's own trade index, which is stable. Using
              // the array position instead makes every row remount when the
              // window slides, restarting the fade-in so rows never reach
              // full opacity.
              <div key={event.index} className="tape-row fade">
                <span className={`tape-side tape-${event.side?.toLowerCase()}`}>
                  {event.side}
                </span>
                <span className="tape-entry num">{cents(event.entry)}</span>
                <span className="tape-title">{event.title || event.category}</span>
                <span className={`tape-pnl num ${(event.pnl ?? 0) >= 0 ? 'pos' : 'neg'}`}>
                  {signedUsd(event.pnl)}
                </span>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}

function Counter({ label, value }: { label: string; value: number }) {
  return (
    <div className="counter">
      <span className="label">{label}</span>
      <span className="counter-value num">{value.toLocaleString()}</span>
    </div>
  );
}
