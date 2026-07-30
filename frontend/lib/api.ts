/**
 * Typed client for the engine.
 *
 * All calls go through the Next rewrite at /engine/* (see next.config.mjs) so
 * the browser stays same-origin and the SSE stream avoids a CORS preflight.
 */

import type {
  BacktestResult,
  BlockDef,
  DatasetStats,
  ExplainResponse,
  ProgressEvent,
  StrategyGraph,
} from './types';

const BASE = '/engine/api';

class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, {
      ...init,
      headers: { 'content-type': 'application/json', ...(init?.headers ?? {}) },
    });
  } catch {
    throw new ApiError(
      'Cannot reach the engine. Start it with `uvicorn app.main:app --port 8000` in backend/.',
      0,
    );
  }

  if (!response.ok) {
    // FastAPI puts validation failures in `detail`; surface that verbatim
    // because compiler errors are written to be read by the user.
    let detail = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      /* keep the status-derived message */
    }
    throw new ApiError(detail, response.status);
  }

  return response.json() as Promise<T>;
}

export const api = {
  blocks: () => request<{ blocks: BlockDef[] }>('/blocks'),
  dataset: () => request<DatasetStats>('/dataset'),

  explain: (graph: StrategyGraph) =>
    request<ExplainResponse>('/explain', {
      method: 'POST',
      body: JSON.stringify(graph),
    }),

  backtest: (graph: StrategyGraph) =>
    request<BacktestResult>('/backtest', {
      method: 'POST',
      body: JSON.stringify({ graph }),
    }),

  saveStrategy: (name: string, description: string, graph: StrategyGraph) =>
    request<{ id: number; name: string }>('/strategies', {
      method: 'POST',
      body: JSON.stringify({ name, description, graph }),
    }),

  strategies: () =>
    request<{ strategies: { id: number; name: string; graph: StrategyGraph }[] }>('/strategies'),
};

export { ApiError };

/**
 * Run a backtest over SSE, calling `onEvent` for each progress frame.
 *
 * Uses fetch + a ReadableStream rather than EventSource because the request
 * is a POST carrying the strategy graph, which EventSource cannot do.
 */
export async function streamBacktest(
  graph: StrategyGraph,
  onEvent: (event: ProgressEvent) => void,
  signal?: AbortSignal,
): Promise<BacktestResult> {
  const response = await fetch(`${BASE}/backtest/stream`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ graph }),
    signal,
  });

  if (!response.ok) {
    let detail = `Backtest failed (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      /* keep default */
    }
    throw new ApiError(detail, response.status);
  }
  if (!response.body) throw new ApiError('No response stream from the engine.', 0);

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let result: BacktestResult | null = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    // SSE frames are separated by a blank line.
    const frames = buffer.split('\n\n');
    buffer = frames.pop() ?? '';

    for (const frame of frames) {
      const line = frame.split('\n').find((l) => l.startsWith('data: '));
      if (!line) continue;
      let event: ProgressEvent;
      try {
        event = JSON.parse(line.slice(6));
      } catch {
        continue;
      }
      if (event.stage === 'error') {
        throw new ApiError(event.message ?? 'The backtest failed.', 500);
      }
      if (event.stage === 'result' && event.payload) {
        result = event.payload;
      }
      onEvent(event);
    }
  }

  if (!result) throw new ApiError('The backtest stream ended without a result.', 0);
  return result;
}
