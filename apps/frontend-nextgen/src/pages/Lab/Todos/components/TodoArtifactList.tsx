import { Button, Empty, Spin } from '@/components/ui';
import type { TodoArtifact } from '@/domain/todos/models';
import { getPreviewKind } from '@/services/workspace/sessionFileUtils';
import { Code2, Download, ExternalLink, Eye, File, FileText, Link2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { TodoFilePreviewModal } from './TodoFilePreviewModal';
import type { TodoFileArtifact } from './useTodoFilePreview';

interface TodoArtifactListProps {
  artifacts: TodoArtifact[];
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void | Promise<void>;
  onReadFile: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
}

interface TodoArtifactPreviewSelection {
  /** Latest artifact seen by polling; only used for version checks and downloads. */
  latestArtifact: TodoFileArtifact;
  /** Snapshot currently rendered. Only changes on open or explicit reload. */
  displayArtifact: TodoFileArtifact;
  missing: boolean;
  contentUpdated: boolean;
}

function isFileArtifact(artifact: TodoArtifact): artifact is TodoFileArtifact {
  return artifact.kind === 'file';
}

/**
 * Content identity used to detect real updates. The backend content_version is
 * preferred; the fallback keeps older responses useful without trusting object
 * identity, which changes on every polling refresh.
 */
function fileArtifactContentVersion(artifact: TodoFileArtifact): string {
  if (artifact.contentVersion) return artifact.contentVersion;
  return `file:${artifact.content.fileName}:${artifact.content.fileType}:${artifact.content.size}`;
}

function formatFileSize(size: number): string {
  if (!Number.isFinite(size) || size <= 0) return '未知大小';
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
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

export function TodoArtifactList({ artifacts, loading, error, onRetry, onReadFile }: TodoArtifactListProps) {
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [previewSelection, setPreviewSelection] = useState<TodoArtifactPreviewSelection | null>(null);
  const [previewReloadToken, setPreviewReloadToken] = useState(0);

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

  // Reconcile the open preview with each polling refresh. The preview owns its
  // own snapshot, so a transient empty/loading list never unmounts the modal.
  useEffect(() => {
    setPreviewSelection((current) => {
      if (!current) return current;
      const displayedId = current.displayArtifact.artifactId;
      let latest = artifacts.find(
        (artifact): artifact is TodoFileArtifact => isFileArtifact(artifact) && artifact.artifactId === displayedId,
      );
      if (!latest) {
        // A runtime may replace an artifact with a new id while keeping the same
        // logical name. Only adopt an unambiguous same-name replacement.
        const sameName = artifacts.filter(
          (artifact): artifact is TodoFileArtifact =>
            isFileArtifact(artifact) && artifact.artifactName === current.displayArtifact.artifactName,
        );
        if (sameName.length === 1) latest = sameName[0];
      }
      if (!latest) {
        // Loading or a failed list refresh cannot prove deletion; keep the last
        // preview. Once a settled refresh confirms absence, show the in-modal
        // unavailable notice instead of closing.
        if (loading || error) return current;
        return current.missing ? current : { ...current, missing: true };
      }
      const changed =
        latest.artifactId !== current.latestArtifact.artifactId ||
        fileArtifactContentVersion(latest) !== fileArtifactContentVersion(current.latestArtifact);
      if (!changed && !current.missing) return current;
      return {
        ...current,
        latestArtifact: latest,
        missing: false,
        contentUpdated: current.contentUpdated || changed,
      };
    });
  }, [artifacts, loading, error]);

  const openPreview = (artifact: TodoFileArtifact) => {
    setPreviewSelection({
      latestArtifact: artifact,
      displayArtifact: artifact,
      missing: false,
      contentUpdated: false,
    });
  };

  const closePreview = () => setPreviewSelection(null);

  const reloadPreview = () => {
    setPreviewSelection((current) =>
      current ? { ...current, displayArtifact: current.latestArtifact, contentUpdated: false } : current,
    );
    setPreviewReloadToken((token) => token + 1);
  };

  const previewModal = previewSelection ? (
    <TodoFilePreviewModal
      artifact={previewSelection.displayArtifact}
      missing={previewSelection.missing}
      contentUpdated={previewSelection.contentUpdated}
      onReload={reloadPreview}
      reloadToken={previewReloadToken}
      onOpenChange={closePreview}
      onDownload={() => void handleFile(previewSelection.latestArtifact, 'attachment')}
      readArtifact={onReadFile}
    />
  ) : null;

  const hasArtifacts = artifacts.length > 0;
  const listBody =
    loading && !hasArtifacts ? (
      <Spin tip="加载产物中…" className="py-12" />
    ) : error && !hasArtifacts ? (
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
    ) : !hasArtifacts ? (
      <Empty compact title="暂无产物" description="Bot 输出的文本、文件、链接和代码会汇总在这里。" />
    ) : (
      <section role="region" aria-label="待办产物" className="space-y-3">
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

        {artifacts.map((artifact) => {
          if (artifact.kind === 'text') {
            return (
              <ArtifactShell
                key={artifact.artifactId}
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
                key={artifact.artifactId}
                icon={<File className="size-4" aria-hidden />}
                title={artifact.artifactName}
                meta={`${artifact.content.fileName} · ${formatFileSize(artifact.content.size)}`}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={!previewable}
                    loading={previewable && previewSelection?.displayArtifact.artifactId === artifact.artifactId}
                    leftIcon={<Eye className="size-4" aria-hidden />}
                    onClick={() => openPreview(artifact)}
                  >
                    预览
                  </Button>
                  {!previewable ? <span className="text-xs text-muted-foreground">该格式暂不支持在线预览</span> : null}
                  <Button
                    variant="secondary"
                    size="sm"
                    loading={busyAction === `${artifact.artifactId}:attachment`}
                    leftIcon={<Download className="size-4" aria-hidden />}
                    onClick={() => void handleFile(artifact, 'attachment')}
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
                key={artifact.artifactId}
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
              key={artifact.artifactId}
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
        })}
      </section>
    );

  return (
    <>
      {listBody}
      {previewModal}
    </>
  );
}
