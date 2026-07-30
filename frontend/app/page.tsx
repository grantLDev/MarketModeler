'use client';

/**
 * The workspace.
 *
 * Three views in sequence — BUILD, RUN, REPORT — because that is the actual
 * shape of the task. The rail on the left carries dataset facts so the
 * numbers you are modelling against are always on screen.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Boot } from '@/components/Boot';
import { Brief } from '@/components/Brief';
import { Builder } from '@/components/Builder';
import { Inspector } from '@/components/Inspector';
import { Report } from '@/components/Report';
import { RunVisualizer, emptyRun, reduceRun, type RunState } from '@/components/RunVisualizer';
import { api, streamBacktest } from '@/lib/api';
import { num, shortDate } from '@/lib/format';
import { PRESETS, newUid } from '@/lib/presets';
import type {
  BacktestResult,
  BlockDef,
  BlockInstance,
  DatasetStats,
  ExplainResponse,
  StrategyGraph,
} from '@/lib/types';

type View = 'build' | 'run' | 'report';

export default function Workspace() {
  const [booted, setBooted] = useState(false);
  const [stats, setStats] = useState<DatasetStats | null>(null);
  const [catalogue, setCatalogue] = useState<BlockDef[]>([]);

  const [name, setName] = useState(PRESETS[0].name);
  const [blocks, setBlocks] = useState<BlockInstance[]>(PRESETS[0].graph.blocks);
  const [selectedUid, setSelectedUid] = useState<string | null>(null);

  const [view, setView] = useState<View>('build');
  const [brief, setBrief] = useState<ExplainResponse | null>(null);
  const [briefError, setBriefError] = useState<string | null>(null);
  const [briefLoading, setBriefLoading] = useState(false);

  const [run, setRun] = useState<RunState>(emptyRun);
  const [result, setResult] = useState<BacktestResult | null>(null);
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const graph: StrategyGraph = useMemo(() => ({ name, blocks }), [name, blocks]);

  const byId = useMemo(
    () => new Map(catalogue.map((definition) => [definition.id, definition])),
    [catalogue],
  );

  const categories = useMemo(() => {
    if (!stats) return [];
    return Array.from(new Set(stats.categories.map((row) => row.category))).sort();
  }, [stats]);

  const combineMode = useMemo(() => {
    const combine = blocks.find((b) => b.block_id === 'combine.logic');
    return (combine?.params.mode as string) ?? 'all';
  }, [blocks]);

  useEffect(() => {
    if (!booted) return;
    api
      .blocks()
      .then((payload) => setCatalogue(payload.blocks))
      .catch(() => setCatalogue([]));
  }, [booted]);

  // Re-read the model whenever it changes: the brief is only useful if it
  // tracks what is actually on the canvas.
  useEffect(() => {
    if (!booted) return;
    let cancelled = false;
    setBriefLoading(true);
    const timer = setTimeout(() => {
      api
        .explain(graph)
        .then((payload) => {
          if (cancelled) return;
          setBrief(payload);
          setBriefError(null);
        })
        .catch((error: Error) => {
          if (cancelled) return;
          setBrief(null);
          setBriefError(error.message);
        })
        .finally(() => !cancelled && setBriefLoading(false));
    }, 220);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [graph, booted]);

  const addBlock = useCallback(
    (blockId: string) => {
      const definition = byId.get(blockId);
      if (!definition) return;
      const params: Record<string, unknown> = {};
      for (const param of definition.params) params[param.key] = param.default;
      const instance: BlockInstance = {
        uid: newUid(blockId),
        block_id: blockId,
        params,
        weight: 1,
        enabled: true,
      };
      setBlocks((current) => [...current, instance]);
      setSelectedUid(instance.uid);
    },
    [byId],
  );

  const updateParams = useCallback((uid: string, params: Record<string, unknown>) => {
    setBlocks((current) =>
      current.map((instance) => (instance.uid === uid ? { ...instance, params } : instance)),
    );
  }, []);

  const loadPreset = useCallback((key: string) => {
    const preset = PRESETS.find((p) => p.key === key);
    if (!preset) return;
    setName(preset.graph.name);
    setBlocks(preset.graph.blocks.map((b) => ({ ...b, uid: newUid(b.block_id) })));
    setSelectedUid(null);
    setResult(null);
    setView('build');
  }, []);

  const execute = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setRunning(true);
    setRunError(null);
    setResult(null);
    setRun(emptyRun);
    setView('run');

    // The engine finishes in well under a second, which would make the
    // visualization a flicker. Events are buffered and replayed at a
    // readable rate instead of being slowed down server-side — the data and
    // its order are exactly what the engine produced, only the playback is
    // paced. Reduced-motion users skip straight to the report.
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const queue: typeof run.tape = [];
    let streamDone = false;

    const drain = new Promise<void>((resolve) => {
      if (reduced) {
        resolve();
        return;
      }
      const timer = window.setInterval(() => {
        if (controller.signal.aborted) {
          window.clearInterval(timer);
          resolve();
          return;
        }
        const batch = queue.splice(0, 2);
        if (batch.length) {
          setRun((current) => batch.reduce(reduceRun, current));
        } else if (streamDone) {
          window.clearInterval(timer);
          resolve();
        }
      }, 45);
    });

    try {
      const payload = await streamBacktest(
        graph,
        (event) => {
          // Structural events land immediately so the funnel and phase
          // markers keep up; the trade tape is what gets paced.
          if (reduced || event.stage !== 'trade') {
            setRun((current) => reduceRun(current, event));
          } else {
            queue.push(event);
          }
        },
        controller.signal,
      );
      streamDone = true;
      await drain;
      if (controller.signal.aborted) return;
      setResult(payload);
      setView('report');
    } catch (error) {
      streamDone = true;
      if (controller.signal.aborted) return;
      setRunError(error instanceof Error ? error.message : 'The backtest failed.');
      setView('build');
    } finally {
      setRunning(false);
    }
  }, [graph]);

  const selected = blocks.find((instance) => instance.uid === selectedUid) ?? null;
  const selectedDef = selected ? byId.get(selected.block_id) : null;

  if (!booted) {
    return (
      <Boot
        onDone={(payload) => {
          setStats(payload);
          setBooted(true);
        }}
      />
    );
  }

  return (
    <div className="shell">
      <aside className="rail">
        <div className="brand">
          <span className="brand-mark">MARKET</span>
          <span className="brand-mark brand-mark-2">MODELER</span>
          <span className="label brand-sub">Prediction market lab</span>
        </div>

        <nav className="rail-nav">
          {(
            [
              ['build', 'Build'],
              ['run', 'Run'],
              ['report', 'Report'],
            ] as const
          ).map(([id, label]) => {
            const disabled = (id === 'report' && !result) || (id === 'run' && !running && !result);
            return (
              <button
                key={id}
                className={`rail-item ${view === id ? 'rail-item-on' : ''}`}
                onClick={() => setView(id)}
                disabled={disabled}
              >
                {label}
              </button>
            );
          })}
        </nav>

        <div className="rail-section">
          <span className="label">Starting points</span>
          <div className="preset-list">
            {PRESETS.map((preset) => (
              <button
                key={preset.key}
                className="preset"
                onClick={() => loadPreset(preset.key)}
                title={preset.note}
              >
                <span className="preset-name">{preset.name}</span>
                <span className="preset-note">{preset.note}</span>
              </button>
            ))}
          </div>
        </div>

        {stats && (
          <div className="rail-section rail-data">
            <span className="label">Loaded data</span>
            <DataRow label="Contracts" value={num(stats.contracts)} />
            <DataRow label="Observations" value={num(stats.observations)} />
            <DataRow label="Tradable" value={num(stats.tradable_observations)} gold />
            <DataRow label="With outcome" value={num(stats.resolved_contracts)} />
            <DataRow label="Price paths" value={num(stats.contracts_with_paths)} />
            <div className="rail-window">
              <span className="label">Window</span>
              <span className="num">
                {shortDate(stats.date_range.start)} → {shortDate(stats.date_range.end)}
              </span>
            </div>
            <p className="rail-note">
              Real Kalshi and Polymarket history. Settlement-pinned quotes are held out
              of every entry decision.
            </p>
          </div>
        )}
      </aside>

      <main className="workspace">
        <header className="strip">
          <input
            className="strip-name"
            value={name}
            onChange={(event) => setName(event.target.value)}
            aria-label="Strategy name"
            spellCheck={false}
          />
          <div className="strip-actions">
            {runError && <span className="strip-error">{runError}</span>}
            <button
              className="btn btn-primary"
              onClick={execute}
              disabled={running || Boolean(briefError)}
            >
              {running ? 'Running…' : 'Run backtest'}
            </button>
          </div>
        </header>

        {view === 'build' && (
          <div className="build-view">
            <div className="build-canvas">
              <Builder
                catalogue={catalogue}
                blocks={blocks}
                selectedUid={selectedUid}
                onSelect={setSelectedUid}
                onAdd={addBlock}
                onRemove={(uid) => {
                  setBlocks((current) => current.filter((b) => b.uid !== uid));
                  if (selectedUid === uid) setSelectedUid(null);
                }}
                onToggle={(uid) =>
                  setBlocks((current) =>
                    current.map((b) => (b.uid === uid ? { ...b, enabled: !b.enabled } : b)),
                  )
                }
              />
            </div>
            <div className="build-side">
              {selected && selectedDef ? (
                <Inspector
                  definition={selectedDef}
                  instance={selected}
                  categories={categories}
                  showWeight={selectedDef.stage === 'signal' && combineMode === 'weighted'}
                  onChange={(params) => updateParams(selected.uid, params)}
                  onWeight={(weight) =>
                    setBlocks((current) =>
                      current.map((b) => (b.uid === selected.uid ? { ...b, weight } : b)),
                    )
                  }
                />
              ) : (
                <Brief data={brief} error={briefError} loading={briefLoading} />
              )}
            </div>
          </div>
        )}

        {view === 'run' && (
          <div className="run-view">
            <RunVisualizer run={run} />
          </div>
        )}

        {view === 'report' && result && (
          <div className="report-view">
            <Report result={result} />
          </div>
        )}
      </main>
    </div>
  );
}

function DataRow({
  label,
  value,
  gold,
}: {
  label: string;
  value: string;
  gold?: boolean;
}) {
  return (
    <div className="data-row">
      <span className="data-label">{label}</span>
      <span className={`num data-value ${gold ? 'data-gold' : ''}`}>{value}</span>
    </div>
  );
}
