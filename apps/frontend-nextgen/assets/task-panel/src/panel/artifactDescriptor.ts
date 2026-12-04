// @asset-migrated: teamclaw 自研资产
/**
 * 产物 V2 归一化 —— Descriptor(读侧富化,kind-tagged)与 legacy TaskArtifactDto
 * 双口径统一收敛为 TaskArtifactView。契约差异在 mapper 层收口(spec §3.1-3):
 * 后端 task-artifact 读侧未富化时 Descriptor 为 null,自然回落 legacy,零切换动作。
 */
import type { TaskArtifactDescriptorDto, TaskArtifactDto } from './contract';
import type { TaskArtifactView } from './types';

function str(v: unknown): string | null {
  return typeof v === 'string' && v.length > 0 ? v : null;
}

/** content_version 允许 string/number;统一转成可比较的字符串。 */
function versionValue(v: unknown): string | null {
  if (typeof v === 'string' && v.length > 0) return v;
  if (typeof v === 'number' && Number.isFinite(v)) return String(v);
  return null;
}

function normalizeStorageType(value: unknown): 'bot_workspace' | 'session_file' | 'object_file' | null {
  const normalized = str(value)?.toLowerCase();
  return normalized === 'bot_workspace' || normalized === 'session_file' || normalized === 'object_file'
    ? normalized
    : null;
}

function msToIso(ms: number): string {
  const d = new Date(ms);
  return Number.isNaN(d.getTime()) ? String(ms) : d.toISOString();
}

function artifactCreateTimeMs(a: TaskArtifactView): number | null {
  const raw = a.updatedAt?.trim();
  if (!raw) return null;
  const time = Date.parse(raw);
  if (!Number.isNaN(time)) return time;
  const numeric = Number(raw);
  return Number.isNaN(numeric) ? null : numeric;
}

/**
 * 产物显示排序:棒次内 gmt_create 正序;同时间反转后端输入序还原 ID 正序。
 * Descriptor 的 created_at 由后端 gmt_create 折算而来;legacy 产物的 created_at
 * 仅为展示串,解析失败时排在可解析产物之后,再按可用的输入序或产物 ID 提供稳定顺序。
 */
export function compareArtifactsByCreationOrder(
  a: TaskArtifactView,
  b: TaskArtifactView,
): number {
  const aTime = artifactCreateTimeMs(a);
  const bTime = artifactCreateTimeMs(b);
  if (aTime !== bTime) {
    if (aTime === null) return 1;
    if (bTime === null) return -1;
    return aTime - bTime;
  }
  if (typeof a.sourceOrder === 'number' && typeof b.sourceOrder === 'number' && a.sourceOrder !== b.sourceOrder) {
    // 后端读侧按 id 倒序给出列表;反转输入序即可在同 gmt_create 下还原 id 正序。
    return b.sourceOrder - a.sourceOrder;
  }
  // 未携带 sourceOrder 的调用方退回 artifact_id 做稳定兜底。
  return a.id.localeCompare(b.id, undefined, { numeric: true });
}

/** kind → legacy type 口径(渲染徽章复用既有 ARTIFACT_TYPE_LABELS) */
function kindToType(kind: TaskArtifactDescriptorDto['kind']): TaskArtifactView['type'] {
  switch (kind) {
    case 'text':
      return 'document';
    case 'file':
      return 'file';
    case 'url_link':
      return 'link';
    case 'code':
      return 'other';
  }
}

export function normalizeDescriptor(
  d: TaskArtifactDescriptorDto,
  fallbackNodeId: string | null,
): TaskArtifactView {
  const c: Record<string, unknown> = d.content ?? {};
  const name =
    d.artifact_name ?? (d.kind === 'file' ? str(c.file_name) : null) ?? d.artifact_id;
  const isFinalArtifact = c.is_final_artifact === 'true';
  const storageType = normalizeStorageType(c.storage_type);
  const storageId = str(c.storage_id);
  // 兼容后端把可选元信息挂在 descriptor 顶层或 content 内的两种演进形态。
  const descriptor = d as TaskArtifactDescriptorDto & { content_version?: unknown; availability?: unknown };
  const contentVersion = versionValue(descriptor.content_version ?? c.content_version);
  const availability = str(descriptor.availability ?? c.availability);
  const linkUrl = d.kind === 'url_link' ? str(c.url) : null;
  const pullRequestUrl = d.kind === 'code' ? str(c.pr_link) : null;
  const codeDescription = d.kind === 'code' ? str(c.pr_desc) : null;
  const fileRef =
    d.kind === 'file' && storageType && storageId
      ? {
          storageType,
          storageId,
          fileId: str(c.file_id),
          fileType: str(c.file_type),
        }
      : null;
  return {
    id: d.artifact_id,
    name,
    type: kindToType(d.kind),
    kind: d.kind,
    // url_link → 业务链接;code → pr_link 承载产物内容本身(后端 spec §3.4 边界澄清)
    url: d.kind === 'url_link' ? linkUrl : d.kind === 'code' ? pullRequestUrl : null,
    summary: d.kind === 'text' ? str(c.text) : codeDescription,
    linkRef: d.kind === 'url_link' ? { url: linkUrl, type: str(c.type) } : null,
    codeRef:
      d.kind === 'code'
        ? {
            codeBaseName: str(c.code_base_name),
            codeBaseAddress: str(c.code_base_address),
            pullRequestUrl,
            description: codeDescription,
          }
        : null,
    nodeId: fallbackNodeId,
    isFinalArtifact,
    owner: d.creator ?? null,
    updatedAt: msToIso(d.created_at),
    contentVersion,
    availability,
    fileRef,
  };
}

function legacyToView(a: TaskArtifactDto, fallbackNodeId: string | null): TaskArtifactView {
  return {
    id: a.artifact_id,
    name: a.name,
    type: a.type,
    kind: null,
    url: a.url ?? null,
    summary: a.summary ?? null,
    linkRef: a.type === 'link' ? { url: a.url ?? null, type: null } : null,
    codeRef: null,
    nodeId: a.node_id ?? fallbackNodeId,
    owner: null,
    updatedAt: a.created_at,
    fileRef: null,
  };
}

/**
 * 合并节点产物:Descriptor(读侧富化,优先/信任新口径)与 legacy 口径按 id 去重。
 * 后端未富化时传入 descriptors=null/undefined,仅回落 legacy。
 */
export function mergeArtifactLists(
  descriptors: TaskArtifactDescriptorDto[] | null | undefined,
  legacy: TaskArtifactDto[] | undefined,
  fallbackNodeId: string | null,
): TaskArtifactView[] {
  const merged = new Map<string, TaskArtifactView>();
  for (const [sourceOrder, d] of (descriptors ?? []).entries()) {
    merged.set(d.artifact_id, { ...normalizeDescriptor(d, fallbackNodeId), sourceOrder });
  }
  const descriptorCount = descriptors?.length ?? 0;
  for (const [index, a] of (legacy ?? []).entries()) {
    if (!merged.has(a.artifact_id)) {
      merged.set(a.artifact_id, {
        ...legacyToView(a, fallbackNodeId),
        sourceOrder: descriptorCount + index,
      });
    }
  }
  return [...merged.values()].sort(compareArtifactsByCreationOrder);
}

/**
 * 可直接作为外链打开的产物地址。Descriptor file 需要携带任务 owner/bot 上下文，
 * 统一交给 useTaskArtifactPreview 调用既有资源服务，禁止在这里猜测 HTTP 路径。
 */
export function artifactViewHref(a: TaskArtifactView): string | null {
  if (a.kind === 'url_link' || a.kind === 'code') return a.url ?? null;
  if (a.kind === 'file') return null;
  // legacy 口径:backend 已给现成 url 则直接用
  return a.url ?? null;
}

/**
 * 产物内容/寻址的稳定版本标识：轮询重建对象时同内容 key 不变，
 * 内容或存储寻址变化（content_version/updatedAt/summary/url/fileId 等）时才变化。
 * 预览据此判断是否需要提示用户刷新，同时避免同内容对象重建触发重新加载。
 */
export function artifactVersionKey(a: TaskArtifactView): string {
  const ref = a.fileRef;
  return [
    a.id,
    a.kind ?? '',
    a.contentVersion === null || a.contentVersion === undefined ? '' : String(a.contentVersion),
    a.updatedAt,
    a.url ?? '',
    a.summary ?? '',
    ref?.storageType ?? '',
    ref?.storageId ?? '',
    ref?.fileId ?? '',
    ref?.fileType ?? '',
  ].join('\u0000');
}
