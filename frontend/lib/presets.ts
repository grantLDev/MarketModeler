/**
 * Starter strategies.
 *
 * Each of these has been run against the shipped dataset and produces a real,
 * non-empty result — they are entry points for exploring, not claims that the
 * strategies are profitable. Two of the three lose money, which is the honest
 * outcome and exactly what the report is for.
 */

import type { StrategyGraph } from './types';

export interface Preset {
  key: string;
  name: string;
  note: string;
  graph: StrategyGraph;
}

let seq = 0;
const uid = (blockId: string) => `${blockId}-${++seq}`;

const block = (block_id: string, params: Record<string, unknown> = {}, weight = 1) => ({
  uid: uid(block_id),
  block_id,
  params,
  weight,
  enabled: true,
});

export const PRESETS: Preset[] = [
  {
    key: 'momentum',
    name: 'Intraday momentum',
    note: 'Follows Polymarket contracts already on the move, exits an hour later.',
    graph: {
      name: 'Intraday momentum',
      blocks: [
        block('universe.venue', { venues: ['polymarket'] }),
        block('universe.price_band', { min_price: 0.05, max_price: 0.95 }),
        block('signal.momentum', { lookback: 4, threshold: 0.02 }),
        block('combine.logic', { mode: 'all', threshold: 0.5 }),
        block('execution.position', {
          exit_rule: 'horizon',
          horizon: 4,
          stake: 100,
          fee_per_contract: 0.01,
          max_trades_per_contract: 1,
        }),
      ],
    },
  },
  {
    key: 'reversion',
    name: 'Overreaction fade',
    note: 'Fades contracts that ran far from their own rolling average.',
    graph: {
      name: 'Overreaction fade',
      blocks: [
        block('universe.venue', { venues: ['polymarket'] }),
        block('universe.price_band', { min_price: 0.1, max_price: 0.9 }),
        block('signal.mean_reversion', { window: 8, deviation: 0.03 }),
        block('combine.logic', { mode: 'all', threshold: 0.5 }),
        block('execution.position', {
          exit_rule: 'horizon',
          horizon: 4,
          stake: 100,
          fee_per_contract: 0.005,
          max_trades_per_contract: 1,
        }),
      ],
    },
  },
  {
    key: 'longshot',
    name: 'Longshot bias, held to settlement',
    note: 'Sells cheap longshots and backs heavy favourites, holding to resolution.',
    graph: {
      name: 'Longshot bias, held to settlement',
      blocks: [
        block('universe.venue', { venues: ['kalshi', 'polymarket'] }),
        block('signal.favorite_longshot', { longshot_max: 0.2, favorite_min: 0.8 }),
        block('combine.logic', { mode: 'all', threshold: 0.5 }),
        block('execution.position', {
          exit_rule: 'resolution',
          horizon: 4,
          stake: 100,
          fee_per_contract: 0.01,
          max_trades_per_contract: 1,
        }),
      ],
    },
  },
];

export const newUid = uid;
