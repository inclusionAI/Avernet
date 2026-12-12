import assert from "node:assert/strict";
import { test } from "node:test";
import { RunLogUploader } from "../src/run-archive/run-log-uploader.js";
import type { IRunLogRepository, RunLogInsert } from "../src/db/repositories/types.js";

function entry(over: Partial<RunLogInsert> = {}): RunLogInsert {
  return {
    flow_id: "flow-1",
    node_id: null,
    level: "info",
    source: "node",
    message: "routine log",
    timestamp: 1_700_000_000,
    ...over,
  };
}

function fakeRepo(insert: (entries: RunLogInsert[]) => Promise<number>) {
  const batches: RunLogInsert[][] = [];
  const repo: IRunLogRepository = {
    insertBatch: async (entries) => {
      batches.push([...entries]);
      return insert(entries);
    },
    findByFlowId: async () => [],
    deleteByFlowId: async () => 0,
    deleteOlderThan: async () => 0,
  };
  return { repo, batches };
}

async function drain(uploader: RunLogUploader): Promise<unknown> {
  return (uploader as unknown as { uploadLoop(force?: boolean): Promise<unknown> }).uploadLoop();
}

test("per-flow buffer cap evicts routine info before critical warn/error entries", async () => {
  const { repo, batches } = fakeRepo(async (entries) => entries.length);
  const uploader = new RunLogUploader(repo, { maxEntriesPerFlow: 3, maxTotalEntries: 100 });

  uploader.enqueue(entry({ message: "info-1" }));
  uploader.enqueue(entry({ message: "info-2" }));
  uploader.enqueue(entry({ message: "info-3" }));
  uploader.enqueue(entry({ level: "error", message: "critical" }));

  const stats = uploader.stats();
  assert.equal(stats.queued, 3);
  assert.equal(stats.droppedEntries, 1);
  assert.equal(stats.droppedCriticalEntries, 0);

  await uploader.flushAll();
  assert.equal(batches.length, 1);
  const sent = batches[0];
  assert.equal(sent.length, 3);
  assert.ok(sent.some((value) => value.level === "error" && value.message === "critical"));
  assert.ok(!sent.some((value) => value.message === "info-1"));
});

test("per-flow cap keeps terminal info over 500 routine info entries", async () => {
  const { repo, batches } = fakeRepo(async (entries) => entries.length);
  const uploader = new RunLogUploader(repo, { maxEntriesPerFlow: 500, maxTotalEntries: 100_000 });

  for (let index = 0; index < 500; index += 1) {
    uploader.enqueue(entry({ message: `routine-${index}` }));
  }
  uploader.enqueue(entry({ message: "Flow completed: status=completed, phase=done" }));

  const stats = uploader.stats();
  assert.equal(stats.queued, 500);
  assert.equal(stats.droppedEntries, 1);
  assert.equal(stats.droppedCriticalEntries, 0);

  await uploader.flushAll();
  const sent = batches[0];
  assert.ok(sent.some((value) => value.message.startsWith("Flow completed:")));
  assert.ok(!sent.some((value) => value.message === "routine-0"));
});

test("global cap keeps terminal info when the queue is full of routine info", async () => {
  const { repo, batches } = fakeRepo(async (entries) => entries.length);
  const uploader = new RunLogUploader(repo, { maxEntriesPerFlow: 100, maxTotalEntries: 500 });

  for (let index = 0; index < 500; index += 1) {
    uploader.enqueue(entry({ flow_id: `flow-${Math.floor(index / 100)}`, message: `routine-${index}` }));
  }
  uploader.enqueue(entry({ flow_id: "terminal-flow", message: "Flow completed: status=completed" }));

  const stats = uploader.stats();
  assert.equal(stats.queued, 500);
  assert.equal(stats.droppedCriticalEntries, 0);

  await uploader.flushAll();
  const sent = batches[0];
  assert.ok(
    sent.some(
      (value) => value.flow_id === "terminal-flow" && value.message.startsWith("Flow completed:"),
    ),
  );
});

test("dropping a critical info entry is counted in droppedCriticalEntries", async () => {
  const { repo } = fakeRepo(async (entries) => entries.length);
  const uploader = new RunLogUploader(repo, { maxEntriesPerFlow: 2, maxTotalEntries: 10 });

  uploader.enqueue(entry({ message: "Flow completed: status=completed, attempt=1" }));
  uploader.enqueue(entry({ message: "Node succeeded: n1" }));
  uploader.enqueue(entry({ message: "Flow blocked: node=n2" }));

  const stats = uploader.stats();
  assert.equal(stats.queued, 2);
  assert.equal(stats.droppedEntries, 1);
  assert.equal(stats.droppedCriticalEntries, 1);
});

test("global cap bounds total buffered entries across flows", async () => {
  const { repo } = fakeRepo(async (entries) => entries.length);
  const uploader = new RunLogUploader(repo, { maxEntriesPerFlow: 4, maxTotalEntries: 4 });

  for (let index = 0; index < 6; index += 1) {
    uploader.enqueue(entry({ flow_id: `flow-${index}`, message: `entry-${index}` }));
  }
  assert.equal(uploader.stats().queued, 4);
  assert.equal(uploader.stats().droppedEntries, 2);
});

test("consecutive upload failures trigger a bounded degraded window", async () => {
  let calls = 0;
  const { repo } = fakeRepo(async () => {
    calls += 1;
    return 0; // repository best-effort failure signal
  });
  const uploader = new RunLogUploader(repo, { maxEntriesPerFlow: 100, maxTotalEntries: 100 });

  for (let attempt = 0; attempt < 5; attempt += 1) {
    uploader.enqueue(entry({ level: "error", message: `attempt-${attempt}` }));
    await drain(uploader);
  }

  assert.equal(calls, 5);
  const degraded = uploader.stats();
  assert.equal(degraded.degraded, true);
  assert.equal(degraded.consecutiveFailures, 0);
  assert.ok(degraded.droppedEntries >= 5);

  // While degraded, the uploader buffers instead of hammering the failed DB.
  uploader.enqueue(entry({ level: "error", message: "during-cooldown" }));
  await drain(uploader);
  assert.equal(calls, 5);
  assert.equal(uploader.stats().queued, 1);
});

test("flushAll drains a successful batch exactly once", async () => {
  const { repo, batches } = fakeRepo(async (entries) => entries.length);
  const uploader = new RunLogUploader(repo, { maxEntriesPerFlow: 100, maxTotalEntries: 100 });
  uploader.enqueue(entry({ message: "a" }));
  uploader.enqueue(entry({ message: "b" }));

  await uploader.flushAll();
  assert.equal(batches.length, 1);
  assert.equal(batches[0].length, 2);
  assert.equal(uploader.stats().queued, 0);
  assert.equal(uploader.stats().uploadCount, 2);
});

test("flushAll bypasses the degraded cooldown for one final attempt", async () => {
  let healthy = false;
  let calls = 0;
  const { repo, batches } = fakeRepo(async (entries) => {
    calls += 1;
    return healthy ? entries.length : 0;
  });
  const now = 1_000_000;
  const uploader = new RunLogUploader(repo, {
    maxEntriesPerFlow: 100,
    maxTotalEntries: 100,
    now: () => now,
  });

  for (let attempt = 0; attempt < 5; attempt += 1) {
    uploader.enqueue(entry({ level: "error", message: `attempt-${attempt}` }));
    await drain(uploader);
  }
  assert.equal(uploader.stats().degraded, true);

  // The database recovers while the uploader is still inside the cooldown
  // window, then SIGTERM/SIGINT calls flushAll.
  healthy = true;
  uploader.enqueue(entry({ level: "error", message: "during-cooldown" }));
  await uploader.flushAll();

  const stats = uploader.stats();
  assert.equal(calls, 6);
  assert.equal(stats.queued, 0);
  assert.deepEqual(stats.lastFlush, {
    attempted: 1,
    confirmed: 1,
    unwritten: 0,
    degradedBypassed: true,
    timedOut: false,
  });
  assert.ok(batches.at(-1)?.some((value) => value.message === "during-cooldown"));
});

test("flushAll reports unwritten entries when the final attempt still fails", async () => {
  let calls = 0;
  const { repo } = fakeRepo(async () => {
    calls += 1;
    return 0;
  });
  const now = 2_000_000;
  const uploader = new RunLogUploader(repo, {
    maxEntriesPerFlow: 100,
    maxTotalEntries: 100,
    now: () => now,
  });

  for (let attempt = 0; attempt < 5; attempt += 1) {
    uploader.enqueue(entry({ level: "error", message: `attempt-${attempt}` }));
    await drain(uploader);
  }

  uploader.enqueue(entry({ level: "warn", message: "unflushed-warning" }));
  await uploader.flushAll();

  const stats = uploader.stats();
  assert.equal(calls, 6);
  assert.equal(stats.queued, 0);
  assert.deepEqual(stats.lastFlush, {
    attempted: 1,
    confirmed: 0,
    unwritten: 1,
    degradedBypassed: true,
    timedOut: false,
  });
});
