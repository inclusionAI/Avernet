import assert from "node:assert/strict";
import { test } from "node:test";
import {
  isCriticalRunLogMessage,
  isVerboseRunLogEnabled,
  shouldPersistRunLog,
} from "../src/run-archive/run-log-policy.js";
import { enqueueRunLog, setRunLogUploader } from "../src/controller.js";

type Entry = {
  level: string;
  source: string | null;
  message: string;
};

const entry = (over: Partial<Entry> = {}): Entry => ({
  level: "info",
  source: "node",
  message: "Node executing: n1",
  ...over,
});

test("drops routine node/workflow/notification info chatter", () => {
  const routine = [
    entry({ source: "node", message: "Node executing: n1 (step), executor=agent, attempt=1/3" }),
    entry({ source: "node", message: "Sub-workflow started: child=child-1, depth=1" }),
    entry({ source: "workflow", message: "Workflow started: wf-1 (Demo workflow)" }),
    entry({ source: "notification", message: "HTTP callback dispatched: event=node_started, node=n1" }),
    entry({ source: "notification", message: "HTTP callback dispatched: workflow_started, workflowId=wf-1" }),
  ];
  for (const value of routine) {
    assert.equal(shouldPersistRunLog(value, false), false, `${value.source}: ${value.message}`);
  }
});

test("keeps error/warn and critical lifecycle/terminal messages", () => {
  const kept = [
    entry({ level: "error", source: "engine", message: "flowRunRepo.insert failed: boom" }),
    entry({ level: "warn", source: "node", message: "Node skipped: n2" }),
    entry({ source: "node", message: "Node failed: n2, executor=agent, attempt=2/2" }),
    entry({ source: "workflow", message: "Flow completed: status=failed, phase=done, duration=1200ms" }),
    entry({ source: "workflow", message: "Flow blocked: node=n3, waitingFor=approval" }),
    entry({ source: "notification", message: "HTTP callback dispatched: event=node_failed, node=n2" }),
    entry({ source: "notification", message: "Dispatching node_failure notification for workflow=wf-1 node=n2" }),
    entry({ source: "node", message: "Node succeeded: n1, executor=agent, attempt=1" }),
  ];
  for (const value of kept) {
    assert.equal(shouldPersistRunLog(value, false), true, `${value.source}: ${value.message}`);
  }
});

test("critical message detector is case-insensitive and rejects empty input", () => {
  assert.equal(isCriticalRunLogMessage("FLOW COMPLETED: status=completed"), true);
  assert.equal(isCriticalRunLogMessage("http callback dispatched: event=node_failed"), true);
  assert.equal(isCriticalRunLogMessage("node executing: n1"), false);
  assert.equal(isCriticalRunLogMessage(undefined), false);
  assert.equal(isCriticalRunLogMessage(""), false);
});

test("verbose switch restores legacy full-volume behavior", () => {
  assert.equal(isVerboseRunLogEnabled({ TASKGUARD_RUN_LOG_VERBOSE: "1" }), true);
  assert.equal(isVerboseRunLogEnabled({ TASKGUARD_RUN_LOG_VERBOSE: "true" }), true);
  assert.equal(isVerboseRunLogEnabled({ AVERNET_RUN_LOG_VERBOSE: " on " }), true);
  assert.equal(isVerboseRunLogEnabled({ TASKGUARD_RUN_LOG_VERBOSE: "0" }), false);
  assert.equal(isVerboseRunLogEnabled({}), false);
  assert.equal(
    shouldPersistRunLog(entry({ source: "notification", message: "HTTP callback dispatched: event=node_started" }), true),
    true,
  );
});

test("representative production-like event sequence drops at least 50% of rows", () => {
  const events: Entry[] = [];
  for (const nodeId of ["n1", "n2", "n3"]) {
    events.push(
      entry({ source: "node", message: `Node executing: ${nodeId} (step), executor=agent, attempt=1/2` }),
      entry({ source: "notification", message: `HTTP callback dispatched: event=node_started, node=${nodeId}` }),
      entry({ source: "node", message: `Node succeeded: ${nodeId}, executor=agent, attempt=1` }),
      entry({ source: "notification", message: `HTTP callback dispatched: event=node_succeeded, node=${nodeId}` }),
    );
  }
  events.push(
    entry({ source: "workflow", message: "Workflow started: wf-1 (Demo workflow)" }),
    entry({ source: "notification", message: "HTTP callback dispatched: workflow_started, workflowId=wf-1" }),
    entry({ source: "workflow", message: "Flow completed: status=completed, phase=done, duration=2400ms" }),
    entry({ level: "error", source: "node", message: "Node failed: n2, executor=agent, attempt=2, error=boom" }),
    entry({ source: "notification", message: "HTTP callback dispatched: event=node_failed, node=n2" }),
    entry({ source: "notification", message: "Dispatching node_failure notification for workflow=wf-1 node=n2" }),
  );

  const kept = events.filter((value) => shouldPersistRunLog(value, false));
  const total = events.length;
  const reduction = (total - kept.length) / total;
  assert.ok(
    reduction >= 0.5,
    `expected >=50% reduction, got ${(reduction * 100).toFixed(1)}% (kept ${kept.length}/${total})`,
  );
  // Critical retention must be observable inside the same sequence.
  assert.ok(kept.some((value) => value.message.startsWith("Flow completed:")));
  assert.ok(kept.some((value) => value.level === "error" && value.message.startsWith("Node failed:")));
});

test("controller.enqueueRunLog applies the sampling gate before the uploader queue", () => {
  const forwarded: string[] = [];
  setRunLogUploader({
    enqueue: (value) => forwarded.push(value.message),
    start: () => {},
    shutdown: () => {},
    flushAll: async () => {},
  });
  try {
    enqueueRunLog({
      flow_id: "flow-controller",
      node_id: "n1",
      level: "info",
      source: "notification",
      message: "HTTP callback dispatched: event=node_started, node=n1",
      timestamp: 1,
    });
    enqueueRunLog({
      flow_id: "flow-controller",
      node_id: "n1",
      level: "info",
      source: "workflow",
      message: "Flow completed: status=completed, phase=done",
      timestamp: 2,
    });
    enqueueRunLog({
      flow_id: "flow-controller",
      node_id: "n1",
      level: "error",
      source: "node",
      message: "Node failed: n1, executor=agent, attempt=1, error=boom",
      timestamp: 3,
    });
  } finally {
    setRunLogUploader(null);
  }
  assert.deepEqual(forwarded, [
    "Flow completed: status=completed, phase=done",
    "Node failed: n1, executor=agent, attempt=1, error=boom",
  ]);
});
