import { FLOW_THRESHOLD_DEFAULT_SECONDS, NODE_THRESHOLD_SECONDS } from '../../shared/abnormal-runs.js';
import type { AbnormalRunQuery, AbnormalRunReader } from '../contracts/abnormal-runs.js';

export function createAbnormalRunService(reader: AbnormalRunReader) {
  return {
    async list(query: AbnormalRunQuery) {
      const flowThreshold = query.kind === 'all' || query.kind === 'flow-no-running-node'
        ? { flowThresholdSeconds: query.flowThresholdSeconds ?? FLOW_THRESHOLD_DEFAULT_SECONDS }
        : {};
      const page = await reader.list({ ...query, ...flowThreshold, thresholdSeconds: NODE_THRESHOLD_SECONDS });
      return { ...page, ...flowThreshold, thresholdSeconds: NODE_THRESHOLD_SECONDS };
    },
  };
}
