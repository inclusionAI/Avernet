import type { AuditedRetryDagAssignment } from '../contracts/audited-retry.js';

/** The persisted launch pin can corroborate, but never select, the server's
 * release. A historical deploy locator is not a hash of the workflow graph. */
export function matchesAuditedRetryDagRelease(checkpoint: Record<string, unknown>, assignment: AuditedRetryDagAssignment): boolean {
  const { workflowId, workflowVersion, packId, deployNumber, tagName, definitionDigest } = assignment;
  const { workflowPin } = checkpoint;
  if (checkpoint.workflowId !== workflowId || checkpoint.workflowVersion !== workflowVersion
    || typeof packId !== 'string' || !packId || !Number.isSafeInteger(workflowVersion) || workflowVersion < 1
    || !Number.isSafeInteger(deployNumber) || deployNumber < 1 || tagName !== `deploy/${workflowId}/#${deployNumber}`
    || !workflowPin || typeof workflowPin !== 'object' || Array.isArray(workflowPin)) return false;
  const pin = workflowPin as Record<string, unknown>;
  return pin.source === 'deploy-history' && pin.workflowId === workflowId && pin.workflowVersion === workflowVersion
    && pin.packId === packId && pin.deployNumber === deployNumber && pin.tagName === tagName
    && (pin.workflowDigest === `deploy:${workflowVersion}:${deployNumber}`
      || pin.workflowDigest === `sha256:${definitionDigest}` || pin.workflowDigest === definitionDigest);
}
