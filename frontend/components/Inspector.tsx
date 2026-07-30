'use client';

/**
 * Block inspector.
 *
 * Parameters on top, the full explanation underneath. The explanation is not
 * a tooltip — the target user is deciding whether a block belongs in their
 * model, and that needs a paragraph, not a hint.
 */

import type { BlockDef, BlockInstance, ParamDef } from '@/lib/types';

interface InspectorProps {
  definition: BlockDef;
  instance: BlockInstance;
  categories: string[];
  onChange: (params: Record<string, unknown>) => void;
  onWeight: (weight: number) => void;
  showWeight: boolean;
}

export function Inspector({
  definition,
  instance,
  categories,
  onChange,
  onWeight,
  showWeight,
}: InspectorProps) {
  const set = (key: string, value: unknown) =>
    onChange({ ...instance.params, [key]: value });

  const optionsFor = (param: ParamDef) => {
    // Categories are data-driven, so the registry ships an empty list and the
    // UI fills it from whatever the loaded dataset actually contains.
    if (param.key === 'categories' && param.options.length === 0) {
      return categories.map((category) => ({ value: category, label: category }));
    }
    return param.options;
  };

  return (
    <div className="inspector fade">
      <header className="inspector-head">
        <span className="label">{definition.stage}</span>
        <h3 className="h1" style={{ fontSize: 'var(--t-h2)' }}>
          {definition.label}
        </h3>
      </header>

      <div className="inspector-params">
        {definition.params.map((param) => {
          const value = instance.params[param.key];
          const options = optionsFor(param);

          return (
            <div key={param.key} className="param">
              <label className="label param-label" htmlFor={`${instance.uid}-${param.key}`}>
                {param.label}
                {param.unit ? <span className="param-unit"> ({param.unit})</span> : null}
              </label>

              {(param.type === 'number' || param.type === 'int') && (
                <div className="param-numeric">
                  <input
                    id={`${instance.uid}-${param.key}`}
                    className="field param-input"
                    type="number"
                    value={String(value ?? '')}
                    min={param.min ?? undefined}
                    max={param.max ?? undefined}
                    step={param.step ?? (param.type === 'int' ? 1 : 0.01)}
                    onChange={(event) => {
                      const raw = event.target.value;
                      set(param.key, raw === '' ? '' : Number(raw));
                    }}
                  />
                  {param.min !== null && param.max !== null && (
                    <input
                      className="param-range"
                      type="range"
                      aria-label={`${param.label} slider`}
                      value={Number(value ?? param.min)}
                      min={param.min}
                      max={param.max}
                      step={param.step ?? (param.type === 'int' ? 1 : 0.01)}
                      onChange={(event) => set(param.key, Number(event.target.value))}
                    />
                  )}
                </div>
              )}

              {param.type === 'select' && (
                <select
                  id={`${instance.uid}-${param.key}`}
                  className="field"
                  value={String(value ?? '')}
                  onChange={(event) => set(param.key, event.target.value)}
                >
                  {options.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              )}

              {param.type === 'multiselect' && (
                <div className="param-multi">
                  {options.length === 0 && (
                    <span className="param-help">No options available in this dataset.</span>
                  )}
                  {options.map((option) => {
                    const selected = Array.isArray(value) && value.includes(option.value);
                    return (
                      <button
                        key={option.value}
                        type="button"
                        className={`toggle ${selected ? 'toggle-on' : ''}`}
                        aria-pressed={selected}
                        onClick={() => {
                          const current = Array.isArray(value) ? [...value] : [];
                          const next = selected
                            ? current.filter((v) => v !== option.value)
                            : [...current, option.value];
                          set(param.key, next);
                        }}
                      >
                        {option.label}
                      </button>
                    );
                  })}
                </div>
              )}

              {param.type === 'boolean' && (
                <button
                  type="button"
                  className={`toggle ${value ? 'toggle-on' : ''}`}
                  aria-pressed={Boolean(value)}
                  onClick={() => set(param.key, !value)}
                >
                  {value ? 'On' : 'Off'}
                </button>
              )}

              {param.help && <p className="param-help">{param.help}</p>}
            </div>
          );
        })}

        {showWeight && (
          <div className="param">
            <label className="label param-label" htmlFor={`${instance.uid}-weight`}>
              Weight
            </label>
            <div className="param-numeric">
              <input
                id={`${instance.uid}-weight`}
                className="field param-input"
                type="number"
                min={0}
                max={10}
                step={0.1}
                value={instance.weight}
                onChange={(event) => onWeight(Number(event.target.value))}
              />
              <input
                className="param-range"
                type="range"
                aria-label="Weight slider"
                min={0}
                max={5}
                step={0.1}
                value={instance.weight}
                onChange={(event) => onWeight(Number(event.target.value))}
              />
            </div>
            <p className="param-help">
              Only used in weighted mode. Each weight you tune counts as another degree
              of freedom against your sample size.
            </p>
          </div>
        )}
      </div>

      <div className="inspector-explain">
        <span className="label">What this does</span>
        <p className="prose">{definition.explanation}</p>
        {definition.degrees_of_freedom > 0 && (
          <p className="inspector-dof">
            Contributes <strong>{definition.degrees_of_freedom}</strong> tunable{' '}
            {definition.degrees_of_freedom === 1 ? 'parameter' : 'parameters'} to the
            overfitting budget.
          </p>
        )}
      </div>
    </div>
  );
}
