import type { AccessibleSpace } from "@avernet/clawweb-shared/server/services/space-directory";
import type { RequestIdentity } from "@avernet/clawweb-shared/server/types/request-identity";

/** Exact identities; neither field is normalized or parsed as a compound key. */
export type SpaceWorkflowBot = { ownerId: string; botId: string };

/** Plugin API: the host selects live, readable Bots within this verified space. */
export interface SpaceWorkflowBotDirectory {
  listAccessibleBots(input: { identity: RequestIdentity; space: AccessibleSpace }): Promise<SpaceWorkflowBot[]>;
}

/** Read-only metadata. ownerId is display metadata, never an authorization input. */
export type SpaceWorkflowItem = {
  workflowId: string;
  title: string;
  packId: string | null;
  updatedAt: number;
  ownerId: string | null;
};

/** Plugin API: union concrete-Bot read/edit grants; never fall back to all workflows. */
export interface SpaceWorkflowReader {
  listForBots(bots: SpaceWorkflowBot[]): Promise<SpaceWorkflowItem[]>;
}

export type SpaceWorkflowListInput = {
  identity: RequestIdentity;
  spaceId: string;
  page: number;
  pageSize: number;
  search?: string;
  revision?: string;
};

export type SpaceWorkflowListResult = {
  items: SpaceWorkflowItem[];
  total: number;
  page: number;
  pageSize: number;
  revision: string;
};

/** Service API v1: fresh membership, Bots and grants; revision binds the whole deduped/searched/sorted collection. */
export interface SpaceWorkflowService {
  list(input: SpaceWorkflowListInput): Promise<SpaceWorkflowListResult>;
}

export type SpaceWorkflowErrorCode = "SPACE_FORBIDDEN" | "COLLECTION_CHANGED" | "DEPENDENCY_UNAVAILABLE";

/** Domain failures carry no HTTP details or dependency error payloads. */
export class SpaceWorkflowError extends Error {
  constructor(readonly code: SpaceWorkflowErrorCode) {
    super(code === "SPACE_FORBIDDEN" ? "Space is not accessible" :
      code === "COLLECTION_CHANGED" ? "Workflow collection changed" : "Workflow dependencies are unavailable");
    this.name = "SpaceWorkflowError";
  }
}
