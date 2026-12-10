import { Button } from '@/components/ui';
import { Modal, ModalContent, ModalTitle } from '@/components/ui/Modal';
import { PreviewPane } from '@/pages/Workspace/components/GroupChatPane/SessionFilesPreviewPane';
import { useTodoFilePreview, type TodoFileArtifact } from './useTodoFilePreview';

function unavailableMessage(artifact: TodoFileArtifact | null): string {
  switch (artifact?.availability) {
    case 'deleted':
      return '该产物已被删除，无法继续预览；预览窗口已保留，可手动关闭。';
    case 'expired':
      return '该产物已过期，无法继续预览；预览窗口已保留，可手动关闭。';
    case 'inaccessible':
      return '该产物暂时无法访问，请稍后重试；预览窗口已保留。';
    default:
      return '产物暂不可用，可能已失效、被删除或暂时无法访问；预览窗口已保留，恢复后可重试。';
  }
}

interface TodoFilePreviewModalProps {
  artifact: TodoFileArtifact | null;
  /** 轮询后产物从列表消失（失效/删除/暂时不可用）；保留窗口并提示，不主动关闭。 */
  unavailable?: boolean;
  /** 用户点击提示条中的重试时触发，由调用方重新拉取产物列表。 */
  onRetry?: () => void;
  onOpenChange: (artifact: TodoFileArtifact | null) => void;
  onDownload: (artifact: TodoFileArtifact) => void;
  readArtifact: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
}

export function TodoFilePreviewModal({
  artifact,
  unavailable = false,
  onRetry,
  onOpenChange,
  onDownload,
  readArtifact,
}: TodoFilePreviewModalProps) {
  const internalPreview = useTodoFilePreview(artifact, readArtifact);

  const notice = unavailable ? (
    <div
      role="alert"
      className="flex shrink-0 flex-wrap items-center gap-2 rounded-lg border border-warning/40 bg-warning/5 px-3 py-2 text-xs text-foreground"
    >
      <span>{unavailableMessage(artifact)}</span>
      {onRetry ? (
        <Button type="button" variant="secondary" size="sm" onClick={onRetry}>
          重试
        </Button>
      ) : null}
    </div>
  ) : internalPreview.stale ? (
    <div
      role="status"
      className="flex shrink-0 flex-wrap items-center gap-2 rounded-lg border border-primary/30 bg-primary/5 px-3 py-2 text-xs text-foreground"
    >
      <span>产物内容已更新，当前预览保持原内容，避免打断阅读。</span>
      <Button type="button" variant="secondary" size="sm" onClick={internalPreview.reload}>
        刷新内容
      </Button>
    </div>
  ) : null;

  return (
    <Modal
      open={artifact !== null}
      onOpenChange={(open) => {
        if (!open) onOpenChange(null);
      }}
    >
      <ModalContent
        size="full"
        className="h-[calc(100vh-4rem)] grid-rows-[auto_minmax(0,1fr)] p-4"
        closeLabel="关闭文件预览"
        aria-describedby={undefined}
      >
        <ModalTitle className="sr-only">待办产物文件预览</ModalTitle>
        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
          {notice}
          <PreviewPane
            file={
              artifact
                ? { name: artifact.content.fileName || artifact.artifactName, size: artifact.content.size }
                : null
            }
            filesStateEmpty={false}
            preview={internalPreview}
            onDownload={() => {
              if (artifact) onDownload(artifact);
            }}
          />
        </div>
      </ModalContent>
    </Modal>
  );
}
