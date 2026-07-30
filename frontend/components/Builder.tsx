'use client';

/**
 * The model builder.
 *
 * Laid out as an actual pipeline rather than a stack of form fields: four
 * fixed stages in execution order (universe -> signal -> combine -> execution),
 * each a docked rail that blocks slot into. The numbering is real — it is the
 * order the engine runs them in — so it carries information rather than
 * decorating.
 *
 * Selecting a block opens the inspector, which shows its parameters next to
 * the full explanation of what the block does and why it matters. The
 * explanations come from the engine's own registry, so they cannot drift from
 * the behaviour.
 */

import { useMemo } from 'react';
import type { BlockDef, BlockInstance, Stage } from '@/lib/types';

const STAGES: { id: Stage; index: string; title: string; caption: string }[] = [
  {
    id: 'universe',
    index: '01',
    title: 'Universe',
    caption: 'Which contracts are eligible',
  },
  {
    id: 'signal',
    index: '02',
    title: 'Signal',
    caption: 'When to open a position',
  },
  {
    id: 'combine',
    index: '03',
    title: 'Combination',
    caption: 'How signals resolve into one decision',
  },
  {
    id: 'execution',
    index: '04',
    title: 'Execution',
    caption: 'Stake, exit and costs',
  },
];

interface BuilderProps {
  catalogue: BlockDef[];
  blocks: BlockInstance[];
  selectedUid: string | null;
  onSelect: (uid: string | null) => void;
  onAdd: (blockId: string) => void;
  onRemove: (uid: string) => void;
  onToggle: (uid: string) => void;
}

export function Builder({
  catalogue,
  blocks,
  selectedUid,
  onSelect,
  onAdd,
  onRemove,
  onToggle,
}: BuilderProps) {
  const byId = useMemo(
    () => new Map(catalogue.map((definition) => [definition.id, definition])),
    [catalogue],
  );

  const stageBlocks = (stage: Stage) =>
    blocks.filter((instance) => byId.get(instance.block_id)?.stage === stage);

  const availableFor = (stage: Stage) =>
    catalogue.filter((definition) => {
      if (definition.stage !== stage) return false;
      // Combine and execution are singletons; universe and signal repeat.
      if (stage === 'combine' || stage === 'execution') {
        return !blocks.some((instance) => instance.block_id === definition.id);
      }
      return !blocks.some((instance) => instance.block_id === definition.id);
    });

  return (
    <div className="pipeline">
      {STAGES.map((stage, stageIndex) => {
        const docked = stageBlocks(stage.id);
        const available = availableFor(stage.id);

        return (
          <section
            key={stage.id}
            className="stage rise"
            style={{ animationDelay: `${stageIndex * 60}ms` }}
          >
            <header className="stage-head">
              <span className="stage-index">{stage.index}</span>
              <div className="stage-titles">
                <h2 className="h2">{stage.title}</h2>
                <span className="label">{stage.caption}</span>
              </div>
              <span className={`stage-count num ${docked.length ? 'on' : ''}`}>
                {docked.length}
              </span>
            </header>

            <div className="stage-body">
              {docked.length === 0 && (
                <p className="stage-empty prose">
                  {stage.id === 'signal'
                    ? 'A strategy needs at least one signal — without one there is no rule for entering.'
                    : 'Nothing added. Defaults apply.'}
                </p>
              )}

              {docked.map((instance) => {
                const definition = byId.get(instance.block_id);
                if (!definition) return null;
                const active = instance.uid === selectedUid;
                return (
                  <article
                    key={instance.uid}
                    className={`chip ${active ? 'chip-active' : ''} ${
                      instance.enabled ? '' : 'chip-off'
                    }`}
                  >
                    <button
                      type="button"
                      className="chip-main"
                      onClick={() => onSelect(active ? null : instance.uid)}
                      aria-expanded={active}
                    >
                      <span className="chip-label">{definition.label}</span>
                      <span className="chip-summary">{definition.summary}</span>
                    </button>
                    <div className="chip-tools">
                      <button
                        type="button"
                        className="chip-tool"
                        onClick={() => onToggle(instance.uid)}
                        title={instance.enabled ? 'Mute this block' : 'Enable this block'}
                        aria-label={instance.enabled ? 'Mute this block' : 'Enable this block'}
                      >
                        {instance.enabled ? '●' : '○'}
                      </button>
                      <button
                        type="button"
                        className="chip-tool chip-tool-danger"
                        onClick={() => onRemove(instance.uid)}
                        title="Remove this block"
                        aria-label="Remove this block"
                      >
                        ✕
                      </button>
                    </div>
                  </article>
                );
              })}

              {available.length > 0 && (
                <div className="stage-add">
                  {available.map((definition) => (
                    <button
                      key={definition.id}
                      type="button"
                      className="add-chip"
                      onClick={() => onAdd(definition.id)}
                      title={definition.summary}
                    >
                      + {definition.label}
                    </button>
                  ))}
                </div>
              )}
            </div>

            {stageIndex < STAGES.length - 1 && <div className="stage-link" aria-hidden />}
          </section>
        );
      })}
    </div>
  );
}
