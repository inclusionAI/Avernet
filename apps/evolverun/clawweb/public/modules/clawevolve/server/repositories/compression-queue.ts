import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { CompressionError, type CompressionJob, type CompressionQueue, type CompressionResults } from '../contracts/compression-job.js';
import { CASE_COLUMNS, METRIC_COLUMNS } from './context-compression-bench-repository.js';

const RUNS = 'cm_context_compression_bench_runs';
const SLOT = 'cm_context_compression_worker';
const SOURCE = 'tracecomp-web-v1';
const LEASE_MS = 45_000;
const MAX_PENDING = 16;

type Slot = { worker_id: string; label: string; active_run_id: string | null; alive: number };

// SQLite's transaction starts with BEGIN IMMEDIATE. Lock the same singleton on MySQL.
async function readSlot(db: IDatabase, lock = false): Promise<Slot | undefined> {
  const suffix = lock && db.dbType !== 'sqlite' ? ' FOR UPDATE' : '';
  const [row] = await db.query<Slot>(`SELECT worker_id, label, active_run_id,
    CASE WHEN lease_until > ${db.dialect.nowMsSql} THEN 1 ELSE 0 END AS alive FROM ${SLOT} WHERE slot = 1${suffix}`);
  return row;
}
function inactive(): never {
  throw new CompressionError('unavailable', '没有可用的 TraceComp Worker，请联系管理员检查评测环境。');
}
async function insertRows(db: IDatabase, runId: string, part: keyof CompressionResults, results: CompressionResults) {
  // SQL identifiers are exclusively the server's read projection, never keys supplied by a process.
  const columns = (part === 'cases' ? CASE_COLUMNS : METRIC_COLUMNS).split(',').map(s => s.trim()).filter(s => s !== 'id');
  const tuple = `(${columns.map(() => '?').join(',')})`;
  const rows = results[part];
  const size = Math.floor(900 / columns.length);
  for (let i = 0; i < rows.length; i += size) {
    const block = rows.slice(i, i + size);
    const params = block.flatMap(row => {
      if (row.bench_run_id !== runId) throw new Error('Mismatched result scope');
      return columns.map(column => row[column] ?? null);
    });
    const write = await db.exec(`INSERT INTO cm_context_compression_${part} (${columns.join(',')})
      VALUES ${block.map(() => tuple).join(',')}`, params);
    if (write.affectedRows !== block.length) throw new Error('Incomplete result write');
  }
}

/** One serial executor per database. The extra slot is entirely optional for read-only hosts. */
export class SqlCompressionQueue implements CompressionQueue {
  constructor(private readonly db: IDatabase) {}

  async executor(): Promise<string | null> {
    const slot = await readSlot(this.db);
    return slot?.alive ? slot.label : null;
  }

  enqueue(owner: string, job: CompressionJob) {
    const { runId, input } = job;
    const config = JSON.stringify(input);
    return this.db.transaction(async db => {
      const slot = await readSlot(db, true);
      const [existing] = await db.query<{ owner_user_id: string; run_config_json: string; status: string; triggered_by: string }>(
        `SELECT owner_user_id, run_config_json, status, triggered_by FROM ${RUNS} WHERE bench_run_id = ?`, [runId]);
      if (existing) {
        if (existing.owner_user_id !== owner || existing.triggered_by !== SOURCE || existing.run_config_json !== config) {
          throw new CompressionError('conflict', '该提交编号已被使用，请重新发起。');
        }
        return { runId, status: existing.status };
      }
      if (!slot?.alive) inactive();
      const pending = await db.query(`SELECT id FROM ${RUNS} WHERE status = 'pending' AND triggered_by = ? LIMIT ${MAX_PENDING}`, [SOURCE]);
      if (pending.length >= MAX_PENDING) throw new CompressionError('busy', '队列已满，请稍后再试。');
      const write = await db.exec(`INSERT INTO ${RUNS} (bench_run_id, experiment_name, experiment_version, target_type,
        status, suite, scene, dataset_name, dataset_version, split_name, random_seed, algorithm_set_json,
        run_config_json, triggered_by, owner_user_id)
        VALUES (?, ?, 'v1', 'context_compression', 'pending', 'tracecomp-offline-v1', ?, 'TraceComp',
          'workflow-dag-faultbench.v0.1', 'dev', ?, ?, ?, ?, ?)`,
        [runId, input.name, slot.label, input.seed, JSON.stringify(input.algorithms), config, SOURCE, owner]);
      if (write.affectedRows !== 1) throw new Error('Job not persisted');
      return { runId, status: 'pending' };
    });
  }

  heartbeat(worker: string, label: string) {
    return this.db.transaction(async db => {
      const current = await readSlot(db, true);
      if (!current) inactive();
      if (current.alive && current.worker_id !== worker) return false;
      if (!current.alive && current.active_run_id) {
        // An abandoned job must never be re-run or accept a late result from the former holder.
        await db.exec(`UPDATE ${RUNS} SET status = 'failed', completed_at = ${db.dialect.nowMsSql}
          WHERE bench_run_id = ? AND triggered_by = ? AND status = 'running'`, [current.active_run_id, SOURCE]);
      }
      await db.exec(`UPDATE ${SLOT} SET worker_id = ?, label = ?, active_run_id = ?,
        lease_until = ${db.dialect.nowMsSql} + ${LEASE_MS} WHERE slot = 1`,
        [worker, label, current.alive ? current.active_run_id : null]);
      return true;
    });
  }

  claim(worker: string) {
    return this.db.transaction(async db => {
      const slot = await readSlot(db, true);
      if (!slot?.alive || slot.worker_id !== worker) inactive();
      if (slot.active_run_id) return null;
      const [next] = await db.query<{ bench_run_id: string; run_config_json: string }>(
        `SELECT bench_run_id, run_config_json FROM ${RUNS} WHERE status = 'pending' AND triggered_by = ? ORDER BY id LIMIT 1`, [SOURCE]);
      if (!next) return null;
      const { affectedRows } = await db.exec(`UPDATE ${RUNS} SET status = 'running', scene = ?, started_at = ${db.dialect.nowMsSql}
        WHERE bench_run_id = ? AND triggered_by = ? AND status = 'pending'`, [slot.label, next.bench_run_id, SOURCE]);
      if (affectedRows !== 1) return null;
      const active = await db.exec(`UPDATE ${SLOT} SET active_run_id = ? WHERE slot = 1`, [next.bench_run_id]);
      if (active.affectedRows !== 1) throw new Error('Missing worker slot');
      return { runId: next.bench_run_id, config: next.run_config_json };
    });
  }

  settle(worker: string, runId: string, results: CompressionResults | null) {
    return this.db.transaction(async db => {
      const slot = await readSlot(db, true);
      if (!slot?.alive || slot.worker_id !== worker || slot.active_run_id !== runId) inactive();
      if (results) {
        await insertRows(db, runId, 'cases', results);
        await insertRows(db, runId, 'metrics', results);
      }
      const write = await db.exec(`UPDATE ${RUNS} SET status = ?, completed_at = ${db.dialect.nowMsSql}
        WHERE bench_run_id = ? AND triggered_by = ? AND status = 'running'`, [results ? 'completed' : 'failed', runId, SOURCE]);
      if (write.affectedRows !== 1) throw new Error('Experiment already settled');
      await db.exec(`UPDATE ${SLOT} SET active_run_id = NULL WHERE slot = 1`, []);
    });
  }

  async release(worker: string) {
    await this.db.exec(`UPDATE ${SLOT} SET lease_until = 0 WHERE slot = 1 AND worker_id = ? AND active_run_id IS NULL`, [worker]);
  }
}
