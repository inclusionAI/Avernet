export const NODE_THRESHOLD_SECONDS = 30 * 60;
export const FLOW_THRESHOLD_DEFAULT_SECONDS = 6 * 60 * 60;
export const FLOW_THRESHOLD_MIN_SECONDS = 30 * 60;
export const FLOW_THRESHOLD_MAX_SECONDS = 168 * 60 * 60;
export const FLOW_THRESHOLD_STEP_SECONDS = 30 * 60;

export type AbnormalRunKind = 'all' | 'node-long-running' | 'flow-no-running-node';

export function isFlowThresholdSeconds(seconds: number): boolean {
  return Number.isInteger(seconds) && seconds >= FLOW_THRESHOLD_MIN_SECONDS
    && seconds <= FLOW_THRESHOLD_MAX_SECONDS && seconds % FLOW_THRESHOLD_STEP_SECONDS === 0;
}

type RunIdentity = {
  runId: string;
  workflowVersion: number | null;
  engine: string | null;
};

type NodeAbnormalRun = RunIdentity & {
  /** Absent on the original node-only endpoint response. */
  kind?: 'node-long-running';
  matchCount: number;
  node: {
    id: string;
    title: string | null;
    attempt: number;
    /** Unix seconds. */
    startedAt: number;
    elapsedSeconds: number;
  };
};

type FlowAbnormalRun = RunIdentity & {
  kind: 'flow-no-running-node';
  flow: {
    /** Unix seconds; age is measured from this time, not from the last node. */
    startedAt: number;
    elapsedSeconds: number;
    runningNodeCount: 0;
    hasNodeHistory: boolean;
    lastFinishedNode: { id: string; title: string | null; attempt: number; completedAt: number } | null;
  };
};

/** Read-only evidence from the workflow run and node-execution projections. */
export type AbnormalRunItem = NodeAbnormalRun | FlowAbnormalRun;

/** Start of the evidence (attempt or flow), then exact Run ID. */
export type AbnormalRunCursor = { sortStartedAt: number; runId: string };

export type AbnormalRunsResponse = {
  /** Server-side observation time in Unix seconds. */
  observedAt: number;
  thresholdSeconds: number;
  flowThresholdSeconds?: number;
  items: AbnormalRunItem[];
  nextCursor: string | null;
};
