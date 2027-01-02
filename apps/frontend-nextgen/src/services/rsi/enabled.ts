/** Browser entry visibility only; Backend authorizes each operation. */
export function isRsiEnabled(): boolean {
  const runtime = typeof window === 'undefined' ? undefined
    : (window as { AVERNET_RUNTIME_CONFIG?: { RSI_ENABLED?: unknown } }).AVERNET_RUNTIME_CONFIG;
  return runtime?.RSI_ENABLED === true;
}
