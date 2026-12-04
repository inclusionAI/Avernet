/** Read-only evidence from the workflow run and node-execution projections. */
export type AbnormalRunItem = {
  runId: string;
  workflowVersion: number | null;
  engine: string | null;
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

/** Internal keyset; the HTTP representation wraps it in an opaque cursor. */
export type AbnormalRunCursor = { nodeStartedAt: number; runId: string };

export type AbnormalRunsResponse = {
  /** Server-side observation time in Unix seconds. */
  observedAt: number;
  thresholdSeconds: number;
  items: AbnormalRunItem[];
  nextCursor: string | null;
};
