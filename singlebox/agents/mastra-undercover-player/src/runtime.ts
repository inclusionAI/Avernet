export interface RequestFrame {
  type: string;
  id: string;
  method: string;
  params: Record<string, unknown>;
}

type Send = (frame: object) => void;
type Execute = (message: unknown, session: string, signal: AbortSignal) => Promise<string>;
type Run = {
  session: string;
  controller: AbortController;
  state: 'running' | 'aborting' | 'terminal';
  work: Promise<void>;
};

export class Runtime {
  private readonly runs = new Map<string, Run>();
  private closed = false;

  constructor(private readonly send: Send, private readonly execute: Execute) {}

  private response(id: string, payload: object): void {
    this.send({ type: 'res', id, ok: true, payload });
  }

  private error(id: string, code: string, message: string): void {
    this.send({ type: 'res', id, ok: false, error: { code, message, retryable: false } });
  }

  async dispatch(frame: RequestFrame): Promise<void> {
    if (frame.type !== 'req') return;
    const { id, method, params } = frame;
    if (method === 'chat.abort') {
      const runId = params.run_id;
      const run = typeof runId === 'string' ? this.runs.get(runId) : undefined;
      if (!run) return this.error(id, 'not_found', 'Unknown run');
      if (run.session !== params.session_key) return this.error(id, 'invalid_request', 'Session mismatch');
      if (run.state === 'terminal') return this.response(id, { aborted: true, aborted_run_ids: [] });
      if (run.state === 'aborting') return this.error(id, 'unavailable', 'Cancellation in progress');
      run.state = 'aborting';
      run.controller.abort();
      let timer: ReturnType<typeof setTimeout> | undefined;
      const stopped = await Promise.race([
        run.work.then(() => true),
        new Promise<boolean>(resolve => { timer = setTimeout(() => resolve(false), 2000); }),
      ]);
      clearTimeout(timer);
      if (!stopped) {
        void run.work.then(() => { if (run.state === 'aborting') run.state = 'terminal'; });
        return this.error(id, 'unavailable', 'Cancellation was not confirmed');
      }
      run.state = 'terminal';
      if (!this.closed) this.send({ type: 'event', event: 'chat', seq: 1, payload: { runId, sessionId: run.session, seq: 1, ts: Date.now(), state: 'aborted', stopReason: 'aborted' } });
      return this.response(id, { aborted: true, aborted_run_ids: [runId] });
    }
    if (method === 'chat.history') return this.response(id, { session_key: params.session_key, messages: [] });
    if (method !== 'chat.send' && method !== 'chat.inject') return this.error(id, 'unknown_method', 'Unsupported method');
    const session = params.bcs_session_id;
    if (typeof session !== 'string' || !session || session !== params.session_key)
      return this.error(id, 'invalid_request', 'Canonical session required');
    if (method === 'chat.inject') return this.response(id, {});
    const previous = this.runs.get(id);
    if (previous) {
      if (previous.session !== session) return this.error(id, 'invalid_request', 'Session mismatch');
      return this.response(id, { run_id: id });
    }
    const run: Run = { session, controller: new AbortController(), state: 'running', work: Promise.resolve() };
    this.runs.set(id, run);
    this.response(id, { run_id: id });
    run.work = this.execute(params.message, session, run.controller.signal).then(
      content => this.finish(id, run, { state: 'final', content, stopReason: 'complete' }),
      () => this.finish(id, run, { state: 'error', errorCode: 'PLAYER_ERROR', errorMessage: 'Player execution failed' }),
    );
  }

  private finish(id: string, run: Run, result: object): void {
    if (this.closed || run.state !== 'running') return;
    run.state = 'terminal';
    this.send({ type: 'event', event: 'chat', seq: 1, payload: { runId: id, sessionId: run.session, seq: 1, ts: Date.now(), ...result } });
  }

  close(): void {
    this.closed = true;
    for (const run of this.runs.values()) if (run.state !== 'terminal') run.controller.abort();
  }
}
