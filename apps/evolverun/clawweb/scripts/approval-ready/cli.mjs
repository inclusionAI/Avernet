import { randomUUID } from 'node:crypto';
import { parseArgs } from 'node:util';
import { setTimeout as sleep } from 'node:timers/promises';
import { openDatabase, OperatorError } from './connection.mjs';

const usage = `Usage: node scripts/approval-ready/cli.mjs COMMAND
  print-ddl sqlite|mysql|zdas                print fresh capture + MySQL verifier DDL offline (DBA applies)
  print-seed                                 verify installed capture; print seed SQL (DBA applies)
  status                                     report captureVerified and caughtUp as JSON
  backfill [--batch-size N] [--delay-ms N]   resume until caught up; Ctrl-C at batch boundary
  invalidate                                 commit readiness invalidation before maintenance
Operational fallback: turn off the global approval polling switch in ClawWeb Application Config if verifier checks or its plan are unproven.
See scripts/approval-ready/README.md for the required DBA sequence and connection environment.`;

function integer(value, min, max, message) {
  if (!/^\d+$/.test(value) || Number(value) < min || Number(value) > max) throw new OperatorError(message);
  return Number(value);
}

function parse(argv) {
  if (!argv.length || (argv.length === 1 && ['--help', '-h', 'help'].includes(argv[0]))) return { command: 'help' };
  const [command, ...args] = argv;
  if (command === 'print-ddl' && args.length === 1 && ['mysql', 'zdas', 'sqlite'].includes(args[0])) {
    return { command, driver: args[0] === 'sqlite' ? 'sqlite' : 'mysql2' };
  }
  if (['print-seed', 'invalidate', 'status'].includes(command) && !args.length) return { command };
  if (command === 'backfill') {
    let values;
    try {
      ({ values } = parseArgs({ args, options: { 'batch-size': { type: 'string', default: '50' },
        'delay-ms': { type: 'string', default: '250' } } }));
    } catch { throw new OperatorError('Invalid backfill options. See --help.'); }
    return { command, size: integer(values['batch-size'], 1, 200, 'Batch size must be 1–200.'),
      delay: integer(values['delay-ms'], 25, 60000, 'Delay must be 25–60000 ms.') };
  }
  throw new OperatorError('Invalid command or arguments. See --help.');
}

const json = data => console.log(JSON.stringify(data));

async function backfill(db, workflow, { size, delay }) {
  const controller = new AbortController();
  const interrupt = sig => controller.abort(sig);
  for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, interrupt);
  try {
    let batches = 0;
    while (!controller.signal.aborted) {
      // The module commits the cursor and repairs together. Do not cancel a
      // submitted transaction; stop scheduling new work as soon as signalled.
      const { caughtUp, examined } = await workflow.advanceReadyBackfill(db, size);
      json({ batches: ++batches, examined, caughtUp });
      if (caughtUp) return;
      try { await sleep(delay, undefined, { signal: controller.signal }); }
      catch (error) { if (!controller.signal.aborted) throw error; }
    }
    json({ interrupted: true, batches });
    process.exitCode = controller.signal.reason === 'SIGINT' ? 130 : 143;
  } finally {
    for (const sig of ['SIGINT', 'SIGTERM']) process.off(sig, interrupt);
  }
}

async function main() {
  const options = parse(process.argv.slice(2));
  if (options.command === 'help') { console.log(usage); return; }
  const capture = await import('../../public/modules/workflow/dist/server/repositories/approval-ready-capture.js');
  if (options.command === 'print-ddl') {
    const delimiter = options.driver === 'mysql2' ? '$$' : ';';
    const ddl = capture.generateReadyCaptureDDL(options.driver, randomUUID().replaceAll('-', ''));
    if (options.driver === 'mysql2') console.log('DELIMITER $$');
    for (const statement of ddl) console.log(statement.replace(/;\s*$/, '') + delimiter);
    if (options.driver === 'mysql2') console.log('DELIMITER ;');
    return;
  }
  const workflow = await import('../../public/modules/workflow/dist/server/repositories/approval-ready-backfill.js');
  const db = await openDatabase(process.env, ['print-seed', 'status'].includes(options.command));
  try {
    switch (options.command) {
      case 'print-seed': {
        const generation = await capture.readReadyCaptureGeneration(db);
        if (!/^[a-f0-9]{32}$/.test(generation ?? '')) throw new OperatorError('No complete, verified capture generation. Do not seed.');
        const description = workflow.readyBackfillSeedDescription(generation);
        console.log(workflow.READY_BACKFILL_SEED_SQL.replace('?', `'${description}'`) + ';');
        break;
      }
      case 'status':
        json(await db.transaction(async tx => {
          const caughtUp = await workflow.isReadyBackfilled(tx); // First read: shared marker lock.
          const captureVerified = (await capture.readReadyCaptureGeneration(tx)) !== null;
          return { captureVerified, caughtUp };
        }, { isolation: 'repeatable-read' }));
        break;
      case 'invalidate':
        await workflow.invalidateReadyBackfill(db);
        json({ invalidated: true });
        break;
      case 'backfill': await backfill(db, workflow, options); break;
    }
  } finally { await db.close(); }
}

main().catch(error => {
  // No SQL, credentials, hostnames, paths or untrusted argument strings in logs.
  console.error(error instanceof OperatorError ? error.message :
    'Approval-ready command failed. Keep baseline polling; check build, connection, grants, schema, capture and seed. See the operational fallback in scripts/approval-ready/README.md.');
  process.exitCode = 1;
});
