import { isScalar, parseDocument } from 'yaml';

export const APPROVAL_READY_POLLING_KEY = 'approvalReadyPolling';

export type ReadyPollPolicy = Readonly<{
  mode: 'unknown' | 'off' | 'ready';
}>;

export type ReadyPollConfigRow = {
  config_key: string;
  config_yaml: string;
  enabled: number;
};

export class InvalidReadyPollConfig extends Error {
  readonly code = 'INVALID_APPROVAL_READY_POLLING';
  constructor(message = 'Expected approvalReadyPolling YAML boolean true or false') {
    super(message);
    this.name = 'InvalidReadyPollConfig';
  }
}

/** Parse config_yaml itself (not an application.yaml section wrapper). Never echo stored YAML. */
export function parseReadyPollYaml(raw: string): ReadyPollPolicy {
  if (typeof raw !== 'string') throw new InvalidReadyPollConfig();
  try {
    const { contents, errors, warnings } = parseDocument(raw, { schema: 'core' });
    if (!errors.length && !warnings.length && isScalar(contents) &&
        !contents.tag && !contents.anchor && typeof contents.value === 'boolean') {
      return contents.value ? { mode: 'ready' } : offReadyPollPolicy();
    }
  } catch {
    // Parser exceptions can contain the input. Only expose the fixed validation error.
  }
  throw new InvalidReadyPollConfig();
}

/** Resolve a successfully read row for both the admin display and the runtime. */
export function resolveReadyPollPolicy(row: ReadyPollConfigRow | null): ReadyPollPolicy {
  if (row?.config_key === APPROVAL_READY_POLLING_KEY && row.enabled === 1) {
    try { return parseReadyPollYaml(row.config_yaml); }
    catch (error) {
      if (!(error instanceof InvalidReadyPollConfig)) throw error;
    }
  }
  return offReadyPollPolicy();
}

export function offReadyPollPolicy(): ReadyPollPolicy {
  return { mode: 'off' };
}
