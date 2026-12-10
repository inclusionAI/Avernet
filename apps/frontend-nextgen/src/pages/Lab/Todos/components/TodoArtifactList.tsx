import { Button, Card, Empty, Spin } from '@/components/ui';
import type { TodoArtifact, TodoStageProgress } from '@/domain/todos/models';
import { ChevronDown, ChevronRight, Code2, Download, ExternalLink, Eye, File, FileText, Link2 } from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';
import { getPreviewKind } from '@/services/workspace/sessionFileUtils';
import { TodoFilePreviewModal } from './TodoFilePreviewModal';
import {
  isTodoFileArtifactUnavailable,
  sameTodoFileArtifact,
  type TodoFileArtifact,
} from './useTodoFilePreview';

interface TodoArtifactListProps {
  artifacts: TodoArtifact[];
  stages?: TodoStageProgress[];
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void | Promise<void>;
  onReadFile: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
}

interface TodoArtifactGroup {
  id: string;
  title: string;
  artifacts: TodoArtifact[];
}

const UNASSIGNED_ARTIFACT_GROUP_ID = 'unassigned-artifacts';
const PRODUCT_STAGE_EXECUTION_PREFIX = 'product_stage_';

function formatFileSize(size: number): string {
  if (!Number.isFinite(size) || size <= 0) return '未知大小';
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function artifactStageRolloutId(artifact: TodoArtifact): number | null {
  if (!artifact.executionId.startsWith(PRODUCT_STAGE_EXECUTION_PREFIX)) return null;
  const raw = artifact.executionId.slice(PRODUCT_STAGE_EXECUTION_PREFIX.length);
  const value = Number(raw);
  return Number.isInteger(value) && value > 0 ? value : null;
}

function buildArtifactGroups(artifacts: TodoArtifact[], stages: TodoStageProgress[]): TodoArtifactGroup[] {
  const sortedStages = [...stages].sort((left, right) => left.order - right.order);
  const stageById = new Map<number, TodoStageProgress>();
  const stageByCode = new Map<string, TodoStageProgress>();
  const groups = new Map<string, TodoArtifactGroup>();
  const assigned = new Set<string>();

  sortedStages.forEach((stage) => {
    if (stage.stageRolloutId !== undefined) {
      stageById.set(stage.stageRolloutId, stage);
    }
    stageByCode.set(stage.code, stage);
    groups.set(`stage-${stage.stageInstanceId}`, {
      id: `stage-${stage.stageInstanceId}`,
      title: stage.name,
      artifacts: [],
    });
  });

  artifacts.forEach((artifact) => {
    const stageByArtifactCode = artifact.stageCode
      ? stageByCode.get(artifact.stageCode)
      : undefined;
    const stage = stageByArtifactCode
      ?? (() => {
          const stageRolloutId = artifactStageRolloutId(artifact);
          return stageRolloutId === null ? undefined : stageById.get(stageRolloutId);
        })();
    if (!stage) return;
    const group = groups.get(`stage-${stage.stageInstanceId}`);
    if (!group) return;
    group.artifacts.push(artifact);
    assigned.add(artifact.artifactId);
  });

  const unassignedArtifacts = artifacts.filter((artifact) => !assigned.has(artifact.artifactId));
  if (unassignedArtifacts.length > 0) {
    groups.set(UNASSIGNED_ARTIFACT_GROUP_ID, {
      id: UNASSIGNED_ARTIFACT_GROUP_ID,
      title: '执行产物',
      artifacts: unassignedArtifacts,
    });
  }

  return Array.from(groups.values()).filter((group) => group.artifacts.length > 0);
}

function ArtifactShell({
  icon,
  title,
  meta,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  meta: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <article className="rounded-xl border border-border bg-card px-4 py-3 text-card-foreground">
      <div className="flex items-start gap-3">
        <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-muted text-foreground">
          {icon}
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="m-0 break-words text-sm font-medium">{title}</h3>
          <div className="mt-0.5 text-xs text-muted-foreground">{meta}</div>
          <div className="mt-3">{children}</div>
        </div>
      </div>
    </article>
  );
}

function triggerBlobDownload(blob: Blob, fileName: string) {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = fileName;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(objectUrl);
}

export function TodoArtifactItem({
  artifact,
  previewArtifactId,
  busyAction,
  onPreview,
  onDownload,
}: {
  artifact: TodoArtifact;
  previewArtifactId: string | null;
  busyAction: string | null;
  onPreview: (artifactId: string) => void;
  onDownload: (artifact: TodoFileArtifact, disposition: 'attachment') => void;
}) {
  if (artifact.kind === 'text') {
    return (
      <ArtifactShell
        icon={<FileText className="size-4" aria-hidden />}
        title={artifact.artifactName}
        meta="文本产物"
      >
        <p className="m-0 whitespace-pre-wrap break-words rounded-lg bg-muted px-3 py-2 text-xs leading-5">
          {artifact.content.text}
        </p>
      </ArtifactShell>
    );
  }

  if (artifact.kind === 'file') {
    const previewable = getPreviewKind(artifact.content.fileName, artifact.content.fileType) !== 'other';
    return (
      <ArtifactShell
        icon={<File className="size-4" aria-hidden />}
        title={artifact.artifactName}
        meta={`${artifact.content.fileName} · ${formatFileSize(artifact.content.size)}`}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            disabled={!previewable}
            loading={previewable && previewArtifactId === artifact.artifactId}
            leftIcon={<Eye className="size-4" aria-hidden />}
            onClick={() => onPreview(artifact.artifactId)}
          >
            预览
          </Button>
          {!previewable ? (
            <span className="text-xs text-muted-foreground">该格式暂不支持在线预览</span>
          ) : null}
          <Button
            variant="secondary"
            size="sm"
            loading={busyAction === `${artifact.artifactId}:attachment`}
            leftIcon={<Download className="size-4" aria-hidden />}
            onClick={() => onDownload(artifact, 'attachment')}
          >
            下载
          </Button>
        </div>
      </ArtifactShell>
    );
  }

  if (artifact.kind === 'url_link') {
    return (
      <ArtifactShell
        icon={<Link2 className="size-4" aria-hidden />}
        title={artifact.artifactName}
        meta={artifact.content.type || '链接产物'}
      >
        <a
          href={artifact.content.url}
          target="_blank"
          rel="noreferrer"
          className="inline-flex max-w-full items-center gap-2 break-all text-sm font-medium text-primary hover:underline"
        >
          {artifact.content.url}
          <ExternalLink className="size-4 shrink-0" aria-hidden />
        </a>
      </ArtifactShell>
    );
  }

  return (
    <ArtifactShell
      icon={<Code2 className="size-4" aria-hidden />}
      title={artifact.artifactName}
      meta="代码产物"
    >
      <div className="space-y-3 text-xs">
        <div>
          <div className="text-muted-foreground">代码库</div>
          <a
            href={artifact.content.codeBaseAddress}
            target="_blank"
            rel="noreferrer"
            className="mt-1 inline-flex max-w-full items-center gap-2 break-all font-medium text-primary hover:underline"
          >
            {artifact.content.codeBaseName}
            <ExternalLink className="size-4 shrink-0" aria-hidden />
          </a>
        </div>
        {artifact.content.prLink ? (
          <div>
            <div className="text-muted-foreground">Pull Request</div>
            <a
              href={artifact.content.prLink}
              target="_blank"
              rel="noreferrer"
              className="mt-1 inline-flex max-w-full items-center gap-2 break-all font-medium text-primary hover:underline"
            >
              {artifact.content.prLink}
              <ExternalLink className="size-4 shrink-0" aria-hidden />
            </a>
          </div>
        ) : null}
        {artifact.content.prDesc ? <p className="m-0 whitespace-pre-wrap">{artifact.content.prDesc}</p> : null}
      </div>
    </ArtifactShell>
  );
}

export function TodoArtifactList({
  artifacts,
  stages = [],
  loading,
  error,
  onRetry,
  onReadFile,
}: TodoArtifactListProps) {
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  // 预览持有打开时的产物快照，不随轮询替换的 artifacts 数组重算，避免窗口被重置或关闭。
  const [previewArtifact, setPreviewArtifact] = useState<TodoFileArtifact | null>(null);
  const [previewUnavailable, setPreviewUnavailable] = useState(false);
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const artifactGroups = buildArtifactGroups(artifacts, stages);
  const previewArtifactId = previewArtifact?.artifactId ?? null;

  useEffect(() => {
    if (!previewArtifact) return;
    const latest = artifacts.find(
      (artifact): artifact is TodoFileArtifact =>
        artifact.kind === 'file' && artifact.artifactId === previewArtifact.artifactId,
    );
    if (!latest) {
      // 轮询暂时没带回该产物时保留窗口与已加载内容，只在窗口内提示，不关闭预览。
      setPreviewUnavailable(true);
      return;
    }
    setPreviewUnavailable(isTodoFileArtifactUnavailable(latest));
    setPreviewArtifact((current) => (current && sameTodoFileArtifact(current, latest) ? current : latest));
  }, [artifacts, previewArtifact]);

  const openPreview = (artifactId: string) => {
    const artifact = artifacts.find(
      (item): item is TodoFileArtifact => item.kind === 'file' && item.artifactId === artifactId,
    );
    if (!artifact) return;
    setPreviewArtifact(artifact);
    setPreviewUnavailable(false);
  };

  const closePreview = () => {
    setPreviewArtifact(null);
    setPreviewUnavailable(false);
  };

  const handleFile = async (artifact: TodoFileArtifact, disposition: 'inline' | 'attachment') => {
    const actionKey = `${artifact.artifactId}:${disposition}`;
    setBusyAction(actionKey);
    setActionError(null);
    try {
      const blob = await onReadFile(artifact.artifactId, disposition);
      if (disposition === 'attachment') {
        triggerBlobDownload(blob, artifact.content.fileName || artifact.artifactName);
      }
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '产物文件读取失败');
    } finally {
      setBusyAction(null);
    }
  };

  let content: ReactNode;
  if (loading && artifacts.length === 0) {
    content = <Spin tip="加载产物中…" className="py-12" />;
  } else if (error && artifacts.length === 0) {
    content = (
      <Empty
        compact
        title="产物加载失败"
        description={error}
        action={
          onRetry ? (
            <Button variant="secondary" size="sm" onClick={() => void onRetry()}>
              重试
            </Button>
          ) : undefined
        }
      />
    );
  } else if (artifacts.length === 0) {
    content = <Empty compact title="暂无产物" description="Bot 输出的文本、文件、链接和代码会汇总在这里。" />;
  } else {
    content = (
      <>
        {error ? (
          <div className="rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
            {error}
          </div>
        ) : null}
        {actionError ? (
          <div className="rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
            {actionError}
          </div>
        ) : null}

        {artifactGroups.map((group) => {
          const collapsed = collapsedGroups[group.id] ?? false;
          return (
            <Card key={group.id} className="overflow-hidden rounded-xl border-border shadow-none">
              <Button
                type="button"
                variant="ghost"
                className="flex h-auto w-full items-center gap-2 rounded-none border-0 px-3 py-2 text-left hover:bg-muted/30"
                aria-label={`${collapsed ? '展开' : '收起'}${group.title}`}
                aria-expanded={!collapsed}
                onClick={() =>
                  setCollapsedGroups((current) => ({ ...current, [group.id]: !collapsed }))
                }
              >
                {collapsed ? (
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                ) : (
                  <ChevronDown className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                )}
                <span className="min-w-0 break-words text-sm font-medium text-foreground">{group.title}</span>
                <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                  {group.artifacts.length} 个产物
                </span>
              </Button>
              {collapsed ? null : (
                <div className="border-t border-border px-3 py-3">
                  <div className="space-y-3">
                    {group.artifacts.map((artifact) => (
                      <TodoArtifactItem
                        key={artifact.artifactId}
                        artifact={artifact}
                        previewArtifactId={previewArtifactId}
                        busyAction={busyAction}
                        onPreview={openPreview}
                        onDownload={(fileArtifact, disposition) => void handleFile(fileArtifact, disposition)}
                      />
                    ))}
                  </div>
                </div>
              )}
            </Card>
          );
        })}
      </>
    );
  }

  return (
    <section role="region" aria-label="待办产物" className="space-y-3">
      {content}
      <TodoFilePreviewModal
        artifact={previewArtifact}
        unavailable={previewUnavailable}
        onRetry={onRetry ? () => void onRetry() : undefined}
        onOpenChange={closePreview}
        onDownload={(artifact) => void handleFile(artifact, 'attachment')}
        readArtifact={onReadFile}
      />
    </section>
  );
}
