import { afterEach, describe, expect, it, vi } from 'vitest';
const f = vi.hoisted(() => ({ tick: vi.fn(), close: vi.fn(), security: vi.fn(), router: vi.fn(), construct: vi.fn() }));
vi.mock('@avernet/workflow/server/services/callback-compensation/service', () => ({ CallbackCompensationService: class {
  constructor(...args: unknown[]) { f.construct(...args); }
  tick = f.tick; close = f.close;
} }));
vi.mock('@avernet/workflow/server/routes/callback-compensations', () => ({
  callbackCompensationSecurity: () => f.security, createCallbackCompensationsRouter: () => f.router,
}));
import { createCallbackCompensationRuntime } from '../callback-compensation-runtime.js';
import { fetchTransport } from '@avernet/workflow/server/services/callback-compensation/transport';
afterEach(() => { vi.useRealTimers(); vi.resetAllMocks(); });
describe('request-driven callback compensation lifecycle', () => {
  it('starts without a background sender, extra key, evidence provider or new-table worker', async () => {
    vi.useFakeTimers(); const runtime = createCallbackCompensationRuntime({} as never, 'pre');
    expect(f.construct).toHaveBeenCalledWith({}, { environment: 'pre', transport: fetchTransport });
    runtime.start(); runtime.start(); await vi.advanceTimersByTimeAsync(30000);
    expect(f.tick).not.toHaveBeenCalled(); expect(vi.getTimerCount()).toBe(0);
    await runtime.stop(); expect(f.close).toHaveBeenCalledOnce();
  });
  it('waits for the service to drain explicit in-flight attempts during shutdown', async () => {
    let release!: () => void;
    f.close.mockReturnValue(new Promise<void>(resolve => { release = resolve; }));
    const runtime = createCallbackCompensationRuntime({} as never, 'pre');
    let stopped = false; const stop = runtime.stop().then(() => { stopped = true; });
    await Promise.resolve(); expect(stopped).toBe(false);
    release(); await stop; expect(stopped).toBe(true);
  });
  it('exposes separate early security and authenticated route mounts', () => {
    const runtime = createCallbackCompensationRuntime({} as never, 'pre'); const use = vi.fn();
    runtime.mountSecurity({ use } as never); runtime.mountRoutes({ use } as never);
    expect(use.mock.calls).toEqual([['/api/workflows', f.security], ['/api/workflows', f.router]]);
  });
});
