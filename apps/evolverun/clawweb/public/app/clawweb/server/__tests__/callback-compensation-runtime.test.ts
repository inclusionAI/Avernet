import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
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
beforeEach(() => { f.tick.mockResolvedValue(undefined); f.close.mockResolvedValue(undefined); });
afterEach(() => { vi.useRealTimers(); vi.resetAllMocks(); });
describe('callback compensation worker lifecycle', () => {
  it('starts polling with no evidence provider or extra key', async () => {
    vi.useFakeTimers(); const runtime = createCallbackCompensationRuntime({} as never, 'pre');
    expect(f.construct).toHaveBeenCalledWith({}, { environment: 'pre', transport: fetchTransport });
    runtime.start(); await vi.advanceTimersByTimeAsync(30000);
    expect(f.tick).toHaveBeenCalledTimes(7); await runtime.stop();
    expect(f.close).toHaveBeenCalledOnce();
    runtime.start(); await vi.advanceTimersByTimeAsync(10000);
    expect(f.tick).toHaveBeenCalledTimes(7);
  });
  it('does not overlap ticks and stops claiming queued work before draining an in-flight send', async () => {
    vi.useFakeTimers(); let release!: () => void;
    const inFlight = new Promise<void>(resolve => { release = resolve; }); f.tick.mockReturnValue(inFlight);
    f.close.mockImplementation(() => { release(); return inFlight; });
    const runtime = createCallbackCompensationRuntime({} as never, 'pre', {
      principal: async () => ({ actorId: 'admin', isAdmin: true }), trustedOrigins: [],
    });
    runtime.start(); runtime.start(); await vi.advanceTimersByTimeAsync(20000);
    expect(f.tick).toHaveBeenCalledTimes(1);
    await runtime.stop(); expect(f.close).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(30000); expect(f.tick).toHaveBeenCalledTimes(1);
  });
  it('exposes separate early security and authenticated route mounts', () => {
    const runtime = createCallbackCompensationRuntime({} as never, 'pre'); const use = vi.fn();
    runtime.mountSecurity({ use } as never); runtime.mountRoutes({ use } as never);
    expect(use.mock.calls).toEqual([['/api/workflows', f.security], ['/api/workflows', f.router]]);
  });
});
