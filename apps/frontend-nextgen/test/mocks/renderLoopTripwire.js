/**
 * React render-loop tripwire.
 *
 * Signature of the loop: React logs `Maximum update depth exceeded` when a
 * setState → effect → setState cycle never converges. The loop is synchronous,
 * so it starves the event loop and `testTimeout` never fires — jest just hangs
 * forever and OOMs the CI runner (this took down every Open Core frontend CI
 * run on 2026-12-02 for ~90 minutes per run).
 *
 * So instead of timing out, break the loop on its first frame: React calls
 * `console.error` from inside the cycle, and throwing here kills the cycle and
 * fails the suite within milliseconds — the author sees red on their own
 * machine instead of in CI hours later.
 *
 * Most common cause: a `jest.mock` hook factory returning a fresh object
 * literal per render (e.g. `useRunPolling: () => ({ run: {...} })`) while the
 * component's effect depends on reference identity. Fix: hoist the mock
 * snapshot to a module-level constant.
 */
const rawError = console.error.bind(console);
console.error = function renderLoopTripwire(...args) {
  if (String(args[0] ?? '').includes('Maximum update depth exceeded')) {
    throw new Error(
      '[renderLoopTripwire] React render loop detected: Maximum update depth exceeded. ' +
        'A setState → effect → setState cycle is not converging. The usual cause is a ' +
        'jest.mock hook factory returning a fresh object per render while the component ' +
        'effect depends on reference identity — hoist the mock snapshot to a module-level constant.',
    );
  }
  return rawError(...args);
};
