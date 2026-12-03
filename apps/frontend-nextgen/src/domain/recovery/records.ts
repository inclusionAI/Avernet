import type { RecoveryEffect, RecoveryStatus } from './types';
export type RecoveryRecordStatus = RecoveryStatus | 'not_created' | 'not_needed';
export interface RecoveryRecord {
  recordId: string; diagnosisId: string | null; taskId: string | null;
  botId: string; entityId: string; env: string; botName?: string; sessionKey: string | null;
  conclusion: string; diagnosedAtMs: number | null; createdAtMs: number | null;
  status: RecoveryRecordStatus; phase: string | null; effect: RecoveryEffect | null;
  completionReason: string | null; overview: string;
}
export interface RecoveryRecordPage { items: RecoveryRecord[]; total: number; page: number; pageSize: number; conclusions: string[] }
export type RecoveryRecordDetail = RecoveryRecord & { businessDiagnosis: string | null; systemDiagnosis: string | null };
export type RecoveryRecordFilters = {
  spaceId: string; page: number; pageSize: number; botId?: string; env?: string;
  status?: RecoveryRecordStatus; conclusion?: string; effect?: RecoveryEffect; start?: string; end?: string;
  needsOwner?: boolean;
  succeeded?: boolean;
};
