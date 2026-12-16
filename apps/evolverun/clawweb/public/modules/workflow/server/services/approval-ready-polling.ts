import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { ApprovalCardRow } from '../repositories/approval-card-repository.js';
import { readApprovalBaseline, readApprovalReady } from '../repositories/approval-ready-read.js';

export class ApprovalPollUnavailable extends Error {}
type Signal = 'indexed' | 'empty' | 'error' | 'fallback' | 'busy' | 'shadowMatch' | 'shadowMismatch' | 'shadowSkipped';
type Reader = (tx: IDatabase, limit: number, bot?: string) => Promise<ApprovalCardRow[]>;
const operations = { baseline: readApprovalBaseline, ready: readApprovalReady };
type Operations = { baseline: Reader; ready: Reader };

const MAX_SHADOW_COMPARISONS = 2;
const MAX_FALLBACK_READS = 2;

// Report aggregate outcomes without collecting card IDs.
function counters() {
  let counts: Partial<Record<Signal, number>> = {};
  let since = Date.now();
  return (signal: Signal) => {
    counts[signal] = (counts[signal] ?? 0) + 1;
    if (Date.now() - since >= 60_000) {
      console.info('[approval-ready] poll outcomes', counts);
      since = Date.now(); counts = {};
    }
  };
}

/** One per mounted DB/auth boundary. Selected requests never reuse TTL-cached deliveries. */
export function createReadyPoller(db: IDatabase, mode: 'shadow' | 'ready', ops: Operations = operations,
  observe: (event: Signal) => void = counters()): ReaderService {
  let shadowActive = 0;
  let fallbackActive = 0;
  async function baseline(connection: IDatabase, limit: number, bot?: string) {
    try { return await ops.baseline(connection, limit, bot); }
    catch { observe('error'); throw new ApprovalPollUnavailable('Baseline unavailable'); }
  }
  async function shadow(tx: IDatabase, limit: number, bot?: string) {
    // The baseline is authoritative in shadow mode. Only the extra read is optional.
    if (shadowActive >= MAX_SHADOW_COMPARISONS) {
      observe('shadowSkipped');
      return baseline(tx, limit, bot);
    }
    shadowActive++;
    try {
      const indexed = await ops.ready(tx, limit, bot);
      const authoritative = await baseline(tx, limit, bot);
      observe(isDeepStrictEqual(indexed, authoritative) ? 'shadowMatch' : 'shadowMismatch');
      return authoritative;
    } finally { shadowActive--; }
  }
  return async (limit, bot) => {
    try {
      return await db.transaction(async tx => {
        if (mode === 'shadow') return shadow(tx, limit, bot);
        const indexed = await ops.ready(tx, limit, bot);
        observe(indexed.length ? 'indexed' : 'empty');
        return indexed;
      }, { isolation: 'repeatable-read' });
    } catch (error) {
      if (error instanceof ApprovalPollUnavailable) throw error; // Do not retry a failed shadow baseline.
      observe('error');
      if (mode === 'ready') throw new ApprovalPollUnavailable('Ready index unavailable');
    }

    // Diagnostic shadow still serves the baseline when it cannot compare a snapshot.
    observe('fallback');
    if (fallbackActive >= MAX_FALLBACK_READS) {
      observe('busy');
      throw new ApprovalPollUnavailable('Fallback capacity exceeded');
    }
    fallbackActive++;
    try { return await baseline(db, limit, bot); }
    finally { fallbackActive--; }
  };
}
export type ReaderService = (limit: number, bot?: string) => Promise<ApprovalCardRow[]>;
