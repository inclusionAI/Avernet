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

async function drain(uploader: RunLogUploader): Promise<void> {
  await (uploader as unknown as { uploadLoop(): Promise<void> }).uploadLoop();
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
