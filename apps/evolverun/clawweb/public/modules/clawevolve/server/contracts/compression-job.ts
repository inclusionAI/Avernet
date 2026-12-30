/** v1: a bounded synthetic evaluation. Host paths, models, credentials and shell flags are never inputs. */
export type CompressionInput = {
  name: string;
  cases: number;
  seed: number;
  budgetPercent: number;
  algorithms: string[];
};
export type CompressionJob = { runId: string; input: CompressionInput };
export type CompressionResults = {
  cases: Record<string, string | number | null>[];
  metrics: Record<string, string | number | null>[];
};
export interface CompressionRunner {
  run(job: CompressionJob): Promise<CompressionResults>;
}
export type CompressionReceipt = { runId: string; status: string };
export interface CompressionCommands {
  executor(): Promise<string | null>;
  submit(owner: string, body: unknown): Promise<CompressionReceipt>;
}
export interface CompressionQueue {
  executor(): Promise<string | null>;
  enqueue(owner: string, job: CompressionJob): Promise<CompressionReceipt>;
  heartbeat(worker: string, label: string): Promise<boolean>;
  claim(worker: string): Promise<{ runId: string; config: string } | null>;
  settle(worker: string, runId: string, results: CompressionResults | null): Promise<void>;
  release(worker: string): Promise<void>;
}
export class CompressionError extends Error {
  constructor(readonly kind: 'invalid' | 'unavailable' | 'busy' | 'conflict', message: string) {
    super(message);
  }
}
