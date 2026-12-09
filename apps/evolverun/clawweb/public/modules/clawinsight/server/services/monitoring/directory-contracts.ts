import type { BotDiagnosisRecoveryConfig } from './bot-config-contracts.js';
import type { Engine, DiagnosisPage, MonitoringSummary, MonitoringTarget, MonitoringWindow } from './contracts.js';

/** Plugin API: host-verified identity. No request fields are trusted by the domain service. */
export type MonitoringPrincipal = {
  staffId: string; isAuthenticated: boolean; isClawInsightAdmin: boolean;
  isGlobalAdmin?: boolean;
  tenant: string; allowedTargetEnvs: readonly string[];
};
export type DirectoryScope = { tenant: string; allowedTargetEnvs: readonly string[] };
export type DirectoryBot = MonitoringTarget & { directoryId: string; activeEngine: string; botName: string; ownerId: string; ownerName: string | null; botType?: string | null; ownerVerified?: boolean; isCollaborator?: boolean };
export type BotScope = 'mine' | 'monitored' | 'all';
export type DirectorySearch = {
  principal: MonitoringPrincipal; scope: BotScope; q: string; limit: number; after: string | null;
};
/** Read-only directory, lazy startup, bounded queries. Not collaborator access. */
export interface MonitoringBotDirectory {
  exact(botId: string, scope: DirectoryScope): Promise<DirectoryBot[]>;
  get(target: MonitoringTarget, scope: DirectoryScope): Promise<DirectoryBot | null>;
  search(query: DirectorySearch): Promise<{ items: DirectoryBot[]; hasMore: boolean }>;
}
/** Legacy read locators only; never used to interpret v2 reports. */
export type LegacyReportBinding = { reportedBotId: string; target: MonitoringTarget };
export interface MonitoringTargetResolver {
  /** Exact scoped identity for the monitoring roster. */
  resolveIdentity(identity: MonitoringTarget): Promise<MonitoringTarget>;
  /** v2 writes: exact identity only; never aliases or bare-ID resolution. */
  resolveReport(identity: MonitoringTarget, engine: Engine): Promise<MonitoringTarget>;
  /** Existing read-only legacy routes. Not used by report handlers. */
  resolve(reportedBotId: string): Promise<MonitoringTarget>;
}
/** Opaque references are identifiers, NOT capabilities. ACL is reapplied on every read. */
export interface MonitoringReferences {
  encode(target: MonitoringTarget, tenant: string): string;
  decode(ref: string, tenant: string): MonitoringTarget;
  cursor(after: string, context: string): string;
  readCursor(cursor: string, context: string): string;
}
export type BotOption = {
  hasDiagnosisHistory?: boolean;
  botRef: string; botName: string; botId: string; ownerId: string; env: string;
  activeEngine?: string; botType?: string | null;
  /** Optional host-verified presentation metadata, never configuration authority. */
  ownerVerified?: boolean; isCollaborator?: boolean;
  isServiceBot?: boolean;
  configurationDisabledReason?: string;
  canConfigure?: boolean;
  enrollmentState: 'ENROLLED' | 'NOT_ENROLLED'; monitoring: MonitoringSummary | null;
  configuration?: { diagnosisEnabled: boolean; recoveryEnabled: boolean; version: number };
  capabilities: { canView: true; canRequestEnrollment: boolean };
};
/** The host verifies current Space membership and exact Bot assignment and Editor standing. */
export type MonitoringSpaceBotRead = {
  bots: DirectoryBot[];
  /** Display-only, request-scoped batch authorization; settings writes always reauthorize. */
  configurableBots(bots: readonly DirectoryBot[]): Promise<DirectoryBot[]>;
};
export interface MonitoringSpaceSettings {
  listBots(principal: MonitoringPrincipal, spaceId: string): Promise<DirectoryBot[]>;
  configurableBot(principal: MonitoringPrincipal, spaceId: string, bot: DirectoryBot): Promise<DirectoryBot | null>;
}
/** New host read API can ship before consumers switch to it. */
export interface MonitoringSpaceBrowserSettings extends MonitoringSpaceSettings {
  readBots(principal: MonitoringPrincipal, spaceId: string): Promise<MonitoringSpaceBotRead>;
}
export type BotOptionsPage = { items: BotOption[]; nextCursor: string | null; window: MonitoringWindow };
/** Service API: authenticated monitoring reads and Bot configuration writes. */
export interface MonitoringBrowserApi {
  options(principal: MonitoringPrincipal, query: Record<string, unknown>): Promise<BotOptionsPage>;
  status(principal: MonitoringPrincipal, ref: string, query: Record<string, unknown>): Promise<BotOption>;
  diagnoses(principal: MonitoringPrincipal, ref: string, query: Record<string, unknown>): Promise<DiagnosisPage>;
  enroll(principal: MonitoringPrincipal, input: unknown): Promise<never>;
  configure?(principal: MonitoringPrincipal, input: unknown): Promise<{ updated: number; failed: string[] }>;
  readConfiguration?(principal: MonitoringPrincipal, ref: string): Promise<BotDiagnosisRecoveryConfig | null>;
  replaceConfiguration?(principal: MonitoringPrincipal, ref: string, input: unknown): Promise<BotDiagnosisRecoveryConfig>;
}
