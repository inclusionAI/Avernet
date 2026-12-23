import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';

/** Internal fixed-version launch v1. SQL BIGINT values never pass through Number. */
export type LaunchInput = { workflowId: string; launchKey: string; requestHash: string };
export type AdmitInput = LaunchInput & { candidateHash: string; packDigest: string; workflowDigest: string };
export type BindInput = LaunchInput & { admissionId: string; flowId: string };
export type BoundWorkflowRelease = {
  workflowId: string; releaseId: string; packId: string; deployNumber: number;
  version: number; tagName: string; specJson: string; commit: string;
};
/** An affirmative policy result, never inferred from an HTTP error or missing grant. */
export type LaunchFollow = { kind: 'follow'; source: 'unconfigured' | 'configured' };
export type LaunchCandidate = {
  kind: 'candidate'; candidateHash: string; bindingRevision: string; release: BoundWorkflowRelease;
};
export type LaunchReceipt = {
  kind: 'admitted'; created: boolean; admissionId: string; releaseId: string;
  bindingRevision: string; flowId: string | null;
};

/** Authenticated serving identity. Only the host may supply this, under
 * the same transactional fence as revocations. Not part of the HTTP body. */
export type LaunchProcess = Readonly<{
  requiresRollout?: boolean; deviceId: string; generation: string; stage: 'online'; eligibility: 'admitted';
  botPublicationId: string; baasOnlinePublishId: string;
}>;

/** Supplied by the trusted host, never decoded from the launch payload. The
 * host isolates tenant data and checks enrollment and a stable, online process
 * against its authority in the same transaction as a new admission. */
export type BoundRunAuthority = { permissionId: string; generation: string; side: 'primary' | 'previous'; process?: LaunchProcess };

/** Checkpoint updates cannot create, discard or change the registered attempt. */
export function unchangedWorkflowLaunch(before: Record<string, unknown>, after: Record<string, unknown>): boolean {
  return Object.hasOwn(before, 'workflowLaunch') === Object.hasOwn(after, 'workflowLaunch')
    && isDeepStrictEqual(before.workflowLaunch, after.workflowLaunch);
}

/** Server composition readiness; never selected from user or engine payloads. */
export type WorkflowLaunchProtocol = 'admission' | 'registration';

export type WorkflowLaunchHost = {
  /** Enrolled hosts require the same durable receipt for active-YAML launches. */
  admitFollow?: boolean;
  /** Process-backed hosts must positively identify a personal Bot for an explicit published follow. */
  canFollowPublished?(tx: IDatabase): Promise<boolean>;
  botId: string; ownerId: string; env: string; tenantId: string;
  authorizeReceipt(tx: IDatabase, workflowId: string): Promise<boolean>;
  authorizeNew(tx: IDatabase, workflowId: string): Promise<{ permissionId: string; generation: string; process?: LaunchProcess } | null>;
  /** Zero-table launch only. The host must establish its authoritative BaaS serving/revocation
   * fence on tx, select the admissible side, and return null for stopped/unknown processes.
   * Never implement this as an alias to authorizeNew. */
  authorizeBoundRun?(tx: IDatabase, workflowId: string): Promise<BoundRunAuthority | null>;
  /** Read immutable deployment provenance, never the current target of a mutable tag. */
  resolveCommit(tx: IDatabase, release: Omit<BoundWorkflowRelease, 'commit'>): Promise<string | null>;
};

export class WorkflowLaunchError extends Error {
  constructor(readonly status: 400 | 403 | 409 | 503, readonly code: string) { super(code); }
}
