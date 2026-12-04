import type { AbnormalRunQuery, AbnormalRunReader } from '../contracts/abnormal-runs.js';

const THRESHOLD_SECONDS = 30 * 60;

export function createAbnormalRunService(reader: AbnormalRunReader) {
  return {
    async list(query: AbnormalRunQuery) {
      const page = await reader.list({ ...query, thresholdSeconds: THRESHOLD_SECONDS });
      return { ...page, thresholdSeconds: THRESHOLD_SECONDS };
    },
  };
}
