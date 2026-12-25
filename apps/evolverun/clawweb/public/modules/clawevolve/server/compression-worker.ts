/** Separate process entry point. Never import the CLI or start a poll loop in an HTTP host. */
import { randomUUID } from 'node:crypto';
import { isAbsolute } from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import Database from 'better-sqlite3';
import mysql from 'mysql2/promise';
import { SqliteDatabase, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { resolveDbConfig } from '@avernet/clawweb-shared/server/db/config';
import { TraceCompRunner } from './adapters/tracecomp-runner.js';
import { SqlCompressionQueue } from './repositories/compression-queue.js';
import { ContextCompressionBenchRepository } from './repositories/context-compression-bench-repository.js';
import { processNextCompression } from './services/compression-jobs.js';

function connect(): IDatabase {
  const mode = process.env.DATABASE_MODE;
  if (mode === 'sqlite' && isAbsolute(process.env.SQLITE_PATH ?? '')) {
    return new SqliteDatabase(new Database(process.env.SQLITE_PATH!, { fileMustExist: true }));
  }
  if (mode === 'mysql' || mode === 'zdas') {
    const { host, port, database, user, password } = resolveDbConfig().mysql;
    if (host && database && user && port >= 1 && port <= 65535) {
      return new MysqlDatabase(mysql.createPool({ host, port, database, user, password, connectionLimit: 2 }), mode);
    }
  }
  throw new Error('Invalid database configuration');
}

async function main() {
  const root = process.env.TRACECOMP_ROOT ?? '';
  const label = process.env.TRACECOMP_LABEL?.trim();
  if (!isAbsolute(root) || !label || !/^[\p{L}\p{N} _.-]{1,48}$/u.test(label)) {
    throw new Error('Invalid TraceComp configuration');
  }
  const runner = new TraceCompRunner(root);
  await runner.check();
  const db = connect();
  const queue = new SqlCompressionQueue(db);
  const worker = randomUUID();
  let stopping = false;
  let lost = false;
  let beat: Promise<void> | undefined;
  let timer: NodeJS.Timeout | undefined;
  process.once('SIGINT', () => { stopping = true; });
  process.once('SIGTERM', () => { stopping = true; });
  try {
    // Verify the dedicated schema before advertising availability. Never run app migrations here.
    await new ContextCompressionBenchRepository(db).listRuns({ limit: 1 });
    await db.query('SELECT run_config_json, triggered_by, owner_user_id, algorithm_set_json FROM cm_context_compression_bench_runs WHERE 1=0');
    if (!await queue.heartbeat(worker, label)) throw new Error('Another executor is active');
    timer = setInterval(() => {
      if (beat || lost) return;
      beat = queue.heartbeat(worker, label).then(ok => { lost = !ok; }, () => { lost = true; })
        .finally(() => { beat = undefined; });
    }, 10_000);
    console.info('[tracecomp] ready:', label);
    while (!stopping && !lost) {
      const outcome = await processNextCompression(queue, worker, runner);
      if (outcome === 'idle') await wait(1000);
      else console.info('[tracecomp] job', outcome);
    }
    if (lost) throw new Error('Lost worker lease');
  } finally {
    clearInterval(timer);
    await beat;
    try { await queue.release(worker); } finally { await db.close(); }
  }
}

main().catch(() => {
  console.error('[tracecomp] Worker stopped. Check runner, database configuration, schema and active worker lease.');
  process.exitCode = 1;
});
