import { createHash } from "node:crypto";
import type {
  GuardianMechanismQuery,
  GuardianMechanismRegistryStore,
  GuardianMechanismRevision,
  GuardianMechanismUpsertInput,
} from "../contracts/guardian-rsi.js";

export const DEFAULT_GUARDIAN_MECHANISM: GuardianMechanismRevision = {
  mechanismId: "guardian-policy",
  revision: "1",
  workflowId: null,
  status: "baseline",
  policyDigest: "builtin:guardian-policy-v1",
  operatorCatalogDigest: "builtin:operators-v1",
  provenance: { source: "clawmind-guardian", promotion: "manual-only" },
  createdAt: 0,
  updatedAt: 0,
};

export function guardianMechanismRegistryKey(input: Pick<GuardianMechanismRevision, "mechanismId" | "revision" | "workflowId">): string {
  return createHash("sha256").update(JSON.stringify([
    input.mechanismId,
    input.revision,
    input.workflowId ?? "",
  ])).digest("hex");
}

function normalized(input: GuardianMechanismUpsertInput, now = Date.now()): GuardianMechanismRevision {
  return {
    mechanismId: input.mechanismId.trim(),
    revision: input.revision.trim(),
    workflowId: input.workflowId?.trim() || null,
    status: input.status,
    policyDigest: input.policyDigest.trim(),
    operatorCatalogDigest: input.operatorCatalogDigest?.trim() || null,
    provenance: input.provenance ?? null,
    createdAt: input.createdAt ?? now,
    updatedAt: input.updatedAt ?? now,
  };
}

export class InMemoryGuardianMechanismRegistry implements GuardianMechanismRegistryStore {
  private readonly entries = new Map<string, GuardianMechanismRevision>();

  constructor(seed: GuardianMechanismRevision[] = [DEFAULT_GUARDIAN_MECHANISM]) {
    for (const entry of seed) this.entries.set(guardianMechanismRegistryKey(entry), { ...entry });
  }

  async listMechanisms(options: GuardianMechanismQuery = {}): Promise<GuardianMechanismRevision[]> {
    const workflowId = options.workflowId?.trim() || null;
    return [...this.entries.values()]
      .filter(entry => !workflowId || entry.workflowId === null || entry.workflowId === workflowId)
      .filter(entry => options.includeRetired === true || entry.status !== "retired")
      .sort((left, right) => right.updatedAt - left.updatedAt || left.mechanismId.localeCompare(right.mechanismId));
  }

  async upsertMechanism(input: GuardianMechanismUpsertInput): Promise<GuardianMechanismRevision> {
    const entry = normalized(input);
    const key = guardianMechanismRegistryKey(entry);
    const prior = this.entries.get(key);
    const next = { ...entry, createdAt: prior?.createdAt ?? entry.createdAt };
    this.entries.set(key, next);
    return { ...next };
  }
}
