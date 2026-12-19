import { parseArgs } from 'node:util';
import { setTimeout as sleep } from 'node:timers/promises';
import { openDatabase, OperatorError } from './connection.mjs';

const usage = `Usage: node scripts/approval-ready/cli.mjs COMMAND [--batch-size N] [--delay-ms N]
  backfill   Repair the existing approval ready index in offline batches.
  check      Read only; exit 2 if any differences are found.
  --batch-size N   Keys per batch (1–200, default 50).
  --delay-ms N     Pause between batches (25–60000 ms, default 250).
Ctrl-C stops at a batch boundary. Each run scans from the beginning.
See scripts/approval-ready/README.md for the connection environment and workflow.`;

function integer(value, min, max, message) {
  if (!/^\d+$/.test(value) || Number(value) < min || Number(value) > max) throw new OperatorError(message);
  return Number(value);
}

function parse(argv) {
  if (!argv.length || (argv.length === 1 && ['--help', '-h', 'help'].includes(argv[0]))) return { command: 'help' };
  const [command, ...args] = argv;
  if (command !== 'backfill' && command !== 'check') throw new OperatorError('Invalid command or arguments. See --help.');
  let values;
  try {
    ({ values } = parseArgs({ args, options: {
      'batch-size': { type: 'string', default: '50' },
      'delay-ms': { type: 'string', default: '250' },
    } }));
  } catch { throw new OperatorError('Invalid options. See --help.'); }
  return {
    command,
    batchSize: integer(values['batch-size'], 1, 200, 'Batch size must be 1–200.'),
    delay: integer(values['delay-ms'], 25, 60000, 'Delay must be 25–60000 ms.'),
  };
}

async function scan(db, { command, batchSize, delay }) {
  const { reconcileReadyBatch } = await import('@avernet/workflow/server/repositories/approval-ready-backfill');
  const apply = command === 'backfill';
  const totals = { command, batches: 0, examined: 0, missing: 0, stale: 0, changed: 0 };
  let before = null;
  const controller = new AbortController();
  const { signal } = controller;
  const interrupt = sig => controller.abort(sig);
  for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, interrupt);
  try {
    while (!signal.aborted) {
      // The repository owns the batch transaction. Never cancel an in-flight write
      // or persist/log its cursor: a new invocation always starts at the head.
      const batch = await reconcileReadyBatch(db, { before, batchSize, apply });
      totals.batches++;
      totals.examined += batch.examined;
      totals.missing += batch.missing;
      totals.stale += batch.stale;
      totals.changed += batch.changed;
      before = batch.nextBefore;
      if (signal.aborted) break;
      console.log(JSON.stringify({ ...totals, done: before === null }));
      if (before === null) {
        const differences = totals.missing + totals.stale + totals.changed;
        return !apply && differences > 0 ? 2 : 0;
      }
      try { await sleep(delay, undefined, { signal }); }
      catch (error) { if (!signal.aborted || error.name !== 'AbortError') throw error; }
    }
    console.log(JSON.stringify({ ...totals, done: false, interrupted: true }));
    return signal.reason === 'SIGINT' ? 130 : 143;
  } finally {
    for (const sig of ['SIGINT', 'SIGTERM']) process.off(sig, interrupt);
  }
}

async function main() {
  const options = parse(process.argv.slice(2));
  if (options.command === 'help') { console.log(usage); return; }
  const db = await openDatabase(process.env, options.command === 'check');
  try { process.exitCode = await scan(db, options); }
  finally { await db.close(); }
}

main().catch(error => {
  // No SQL, credentials, hostnames, paths or untrusted argument strings in logs.
  console.error(error instanceof OperatorError ? error.message :
    'Approval-ready command failed. Check the build, connection, grants and existing tables. See scripts/approval-ready/README.md.');
  process.exitCode = 1;
});
