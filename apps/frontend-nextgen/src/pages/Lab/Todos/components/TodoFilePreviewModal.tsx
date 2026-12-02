import { Button } from '@/components/ui';
import { Modal, ModalContent, ModalTitle } from '@/components/ui/Modal';
import { PreviewPane } from '@/pages/Workspace/components/GroupChatPane/SessionFilesPreviewPane';
import { useTodoFilePreview, type TodoFileArtifact } from './useTodoFilePreview';

interface TodoFilePreviewModalProps {
  artifact: TodoFileArtifact | null;
  onOpenChange: (artifact: TodoFileArtifact | null) => void;
  onDownload: (artifact: TodoFileArtifact) => void;
  readArtifact: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
  /** Latest artifact list no longer contains this artifact. Keep the last preview visible. */
  missing?: boolean;
  /** Backend content version advanced while the preview stayed open. */
  contentUpdated?: boolean;
  /** User-requested reload of the latest artifact content. */
  onReload?: () => void;
  reloadToken?: number;
}

export function TodoFilePreviewModal({
  artifact,
  onOpenChange,
  onDownload,
  readArtifact,
  missing = false,
  contentUpdated = false,
  onReload,
  reloadToken = 0,
}: TodoFilePreviewModalProps) {
  const internalPreview = useTodoFilePreview(artifact, readArtifact, reloadToken);
  const showRetry = internalPreview.status === 'error' && Boolean(onReload);
  const hasNotice = missing || contentUpdated || showRetry;

  return (
    <Modal
      open={artifact !== null}
      onOpenChange={(open) => {
        if (!open) onOpenChange(null);
      }}
    >
      <ModalContent
        size="full"
        className={
          hasNotice
            ? 'h-[calc(100vh-4rem)] grid-rows-[auto_auto_minmax(0,1fr)] p-4'
            : 'h-[calc(100vh-4rem)] grid-rows-[auto_minmax(0,1fr)] p-4'
        }
        closeLabel="关闭文件预览"
        aria-describedby={undefined}
      >
        <ModalTitle className="sr-only">待办产物文件预览</ModalTitle>
        {missing ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive"
          >
            <span>该产物已被删除或暂时无法访问，以下为上次加载的内容。</span>
            {onReload ? (
              <Button size="sm" variant="secondary" onClick={onReload}>
                重试
              </Button>
            ) : null}
          </div>
        ) : contentUpdated ? (
          <div
            role="status"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground"
          >
            <span>检测到产物内容已更新，当前预览不会自动打断。</span>
            {onReload ? (
              <Button size="sm" variant="secondary" onClick={onReload}>
                刷新预览
              </Button>
            ) : null}
          </div>
        ) : showRetry ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive"
          >
            <span>预览加载失败，请重试或下载后查看。</span>
            {onReload ? (
              <Button size="sm" variant="secondary" onClick={onReload}>
                重试
              </Button>
            ) : null}
          </div>
        ) : null}
        <PreviewPane
          file={
            artifact ? { name: artifact.content.fileName || artifact.artifactName, size: artifact.content.size } : null
          }
          filesStateEmpty={false}
          preview={internalPreview}
          onDownload={() => {
            if (artifact) onDownload(artifact);
          }}
        />
      </ModalContent>
    </Modal>
  );
}
