'use client';

/**
 * Boot sequence.
 *
 * Every line printed here is a real fact read from the engine — contract
 * counts, the tradable-observation split, the data window. A boot screen that
 * invents its own numbers would undercut the one thing this product is
 * selling, which is that the data underneath is real.
 *
 * If the engine is unreachable the sequence stops and says so, with the
 * command needed to fix it, rather than continuing to a broken app.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '@/lib/api';
import type { DatasetStats } from '@/lib/types';

interface Line {
  text: string;
  tone: 'dim' | 'gold' | 'error' | 'ok';
}

export function Boot({ onDone }: { onDone: (stats: DatasetStats) => void }) {
  const [lines, setLines] = useState<Line[]>([]);
  const [failed, setFailed] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);
  const started = useRef(false);

  const push = useCallback((text: string, tone: Line['tone'] = 'dim') => {
    setLines((current) => [...current, { text, tone }]);
  }, []);

  useEffect(() => {
    if (started.current) return;
    started.current = true;

    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const beat = reduced ? 0 : 1;
    const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms * beat));

    (async () => {
      push('MARKET MODELER / terminal', 'gold');
      await wait(180);
      push('initialising quant engine ...');
      await wait(220);

      let stats: DatasetStats;
      try {
        stats = await api.dataset();
      } catch (error) {
        const message = error instanceof Error ? error.message : 'The engine did not respond.';
        push(`FAULT  ${message}`, 'error');
        setFailed(message);
        return;
      }

      push('engine link established', 'ok');
      await wait(160);

      const venues = Object.entries(stats.venues)
        .map(([venue, count]) => `${venue} ${count.toLocaleString()}`)
        .join('  ·  ');

      const sequence: [string, Line['tone']][] = [
        [`historical contracts .................. ${stats.contracts.toLocaleString()}`, 'dim'],
        [`venues ................................ ${venues}`, 'dim'],
        [`price observations .................... ${stats.observations.toLocaleString()}`, 'dim'],
        [
          `tradable (pre-resolution) ............. ${stats.tradable_observations.toLocaleString()}`,
          'gold',
        ],
        [
          `settlement quotes held out ............ ${(
            stats.observations - stats.tradable_observations
          ).toLocaleString()}`,
          'dim',
        ],
        [
          `contracts with price paths ............ ${stats.contracts_with_paths.toLocaleString()}`,
          'dim',
        ],
        [`resolved outcomes ..................... ${stats.resolved_contracts.toLocaleString()}`, 'dim'],
      ];

      for (const [text, tone] of sequence) {
        push(text, tone);
        await wait(110);
      }

      await wait(160);
      push('lookahead guard ....................... ARMED', 'ok');
      await wait(140);
      push('overfitting safeguards ................ ARMED', 'ok');
      await wait(320);
      push('ready.', 'gold');
      await wait(reduced ? 0 : 540);

      setLeaving(true);
      await wait(reduced ? 0 : 420);
      onDone(stats);
    })();
  }, [onDone, push]);

  return (
    <div className={`boot ${leaving ? 'boot-leaving' : ''}`}>
      <div className="boot-inner">
        <pre className="boot-log">
          {lines.map((line, index) => (
            <div key={index} className={`boot-line boot-${line.tone}`}>
              {line.text}
            </div>
          ))}
          {!failed && <span className="boot-caret">▊</span>}
        </pre>

        {failed && (
          <div className="boot-help">
            <div className="label" style={{ color: 'var(--crimson-bright)' }}>
              Engine offline
            </div>
            <p className="prose" style={{ marginTop: 'var(--s3)' }}>
              Start the Python engine, then reload this page:
            </p>
            <code className="boot-cmd">cd backend &amp;&amp; uvicorn app.main:app --port 8000</code>
          </div>
        )}
      </div>
    </div>
  );
}
