import React, { useCallback, useState } from 'react';
import { artifactVersionKey } from '../artifactDescriptor';
import { downloadTaskArtifact, type TaskArtifactAccessContext } from '../hooks/useTaskArtifactPreview';
import { useTaskPanelHost } from '../hostContext';
import { Empty as StateEmpty } from '../theme';
import { C, PANEL_CSS_VARIABLES } from '../tokens';
import type { TaskArtifactView } from '../types';
import { ArtifactListItem } from './ArtifactListItem';
import { TaskArtifactPreviewDrawer } from './TaskArtifactPreviewDrawer';

export interface ArtifactsSectionProps {
  artifacts: TaskArtifactView[];
  apiBaseUrl: string;
  context: TaskArtifactAccessContext;
  title?: string;
  previewPortalContainer?: HTMLElement | null;
}

interface PreviewSession {
  /** 用户打开预览时的产物快照；轮询不再用列表里的新对象覆盖它。 */
  artifact: TaskArtifactView;
  /** 快照的内容版本，用于判断轮询结果是否带来了新内容。 */
  versionKey: string;
}

function unavailableMessage(availability: string | null | undefined): string {
  switch (availability) {
    case 'deleted':
      return '该产物已被删除，预览窗口将保持打开。你可以关闭后重新打开最新产物。';
    case 'expired':
      return '该产物已过期，无法访问，预览窗口将保持打开。';
    case 'inaccessible':
      return '该产物暂时无法访问，请稍后重试；预览窗口将保持打开。';
    default:
      return '该产物已失效、被删除或暂时无法访问，预览窗口将保持打开。';
  }
}

/** Shared file list for the task side panel and the Lab's “view artifacts” drawer. */
export const ArtifactsSection: React.FC<ArtifactsSectionProps> = ({
  artifacts,
  context,
  title = '产物',
  previewPortalContainer,
}) => {
  const host = useTaskPanelHost();
  const [previewSession, setPreviewSession] = useState<PreviewSession | null>(null);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const latestPreviewArtifact = previewSession
    ? artifacts.find((artifact) => artifact.id === previewSession.artifact.id) ?? null
    : null;
  const latestAvailability = latestPreviewArtifact?.availability ?? null;
  const previewUnavailable =
    previewSession !== null &&
    (latestPreviewArtifact === null || (latestAvailability !== null && latestAvailability !== 'available'));
  const previewUpdateAvailable =
    previewSession !== null &&
    latestPreviewArtifact !== null &&
    !previewUnavailable &&
    artifactVersionKey(latestPreviewArtifact) !== previewSession.versionKey;
  const openPreview = useCallback((artifact: TaskArtifactView) => {
    setPreviewSession({ artifact, versionKey: artifactVersionKey(artifact) });
  }, []);
  const closePreview = useCallback(() => setPreviewSession(null), []);
  const refreshPreview = useCallback(() => {
    if (!latestPreviewArtifact) return;
    setPreviewSession({ artifact: latestPreviewArtifact, versionKey: artifactVersionKey(latestPreviewArtifact) });
  }, [latestPreviewArtifact]);
  const download = async (artifact: TaskArtifactView) => {
    setDownloadingId(artifact.id);
    try {
      await downloadTaskArtifact(artifact, { ...context, host });
    } catch (error) {
      console.warn('[TaskPanel] Artifact download failed', error);
    } finally {
      setDownloadingId(null);
    }
  };
  return (
    <>
      <section data-testid="artifacts-section" style={{ ...PANEL_CSS_VARIABLES, borderTop: `1px solid ${C.border}` }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '16px 20px 0' }}>
          <span style={{ fontSize: 14, fontWeight: 500, color: C.textPrimary }}>{title}</span>
          <span title="产物计数" style={{ fontSize: 12, color: C.textSecondary }}>
            {artifacts.length} 项
          </span>
        </div>
        {artifacts.length === 0 ? (
          <StateEmpty description="暂无产物" minHeight={120} />
        ) : (
          <ul
            style={{
              listStyle: 'none',
              margin: 0,
              padding: '12px 20px 20px',
              display: 'flex',
              flexDirection: 'column',
              gap: 4,
            }}
          >
            {artifacts.map((artifact) => (
              <ArtifactListItem
                key={artifact.id}
                artifact={artifact}
                downloading={downloadingId === artifact.id}
                onPreview={() => openPreview(artifact)}
                onDownload={() => void download(artifact)}
              />
            ))}
          </ul>
        )}
      </section>
      {previewSession && (
        <TaskArtifactPreviewDrawer
          artifact={previewSession.artifact}
          context={context}
          onClose={closePreview}
          portalContainer={previewPortalContainer}
          unavailable={previewUnavailable}
          unavailableMessage={previewUnavailable ? unavailableMessage(latestAvailability) : undefined}
          updateAvailable={previewUpdateAvailable}
          onRefresh={refreshPreview}
        />
      )}
    </>
  );
};
export default ArtifactsSection;
