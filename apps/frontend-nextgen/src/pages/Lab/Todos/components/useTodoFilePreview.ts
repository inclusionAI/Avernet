import type { TodoArtifact } from '@/domain/todos/models';
import type { SessionFilePreviewState } from '@/pages/Workspace/hooks/useSessionFilePreview';
import {
  getFileExt,
  getPreviewKind,
  prettifyJsonText,
  SESSION_FILE_TEXT_PREVIEW_MAX_BYTES,
} from '@/services/workspace/sessionFileUtils';
import { useCallback, useEffect, useRef, useState } from 'react';

export type TodoFileArtifact = Extract<TodoArtifact, { kind: 'file' }>;

export interface TodoFilePreviewState extends SessionFilePreviewState {
  /** 轮询带回的产物版本已变化，但当前仍展示上次加载的内容。 */
  stale: boolean;
  /** 由用户主动触发重新读取，用于消费 stale 内容或手动重试。 */
  reload: () => void;
}

function artifactVersionKey(artifact: TodoFileArtifact): string {
  const { fileName, fileType, size } = artifact.content;
  const fallbackVersion = [fileName, fileType, size, artifact.createdAt].join('\u0000');
  return [artifact.artifactId, artifact.contentVersion ?? fallbackVersion].join('\u0000');
}

/** 轮询替换产物对象时，用业务版本字段判断内容是否真的发生变化。 */
export function sameTodoFileArtifact(left: TodoFileArtifact, right: TodoFileArtifact): boolean {
  return (
    artifactVersionKey(left) === artifactVersionKey(right) &&
    (left.availability ?? null) === (right.availability ?? null)
  );
}

/** 后端可选 availability 明确标记不可用时返回 true；缺省一律视为可用。 */
export function isTodoFileArtifactUnavailable(artifact: TodoFileArtifact | null): boolean {
  return Boolean(artifact?.availability && artifact.availability !== 'available');
}

function readBlobText(blob: Blob): Promise<string> {
  // jsdom 的 Blob 可能没有 text；同时保留旧环境兜底，浏览器优先走原生 Blob.text。
  if (typeof blob.text === 'function') return blob.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ''));
    reader.onerror = () => reject(reader.error ?? new Error('预览文件读取失败'));
    reader.readAsText(blob);
  });
}

const initialPreview: SessionFilePreviewState = {
  kind: 'other',
  status: 'unsupported',
  contentUrl: null,
  text: null,
  truncated: false,
  errorMessage: null,
};

export function useTodoFilePreview(
  artifact: TodoFileArtifact | null,
  readArtifact: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>,
): TodoFilePreviewState {
  const [preview, setPreview] = useState<SessionFilePreviewState>(initialPreview);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [stale, setStale] = useState(false);
  const loadedVersionRef = useRef<string | null>(null);
  const artifactId = artifact?.artifactId ?? null;
  const fileName = artifact?.content.fileName ?? '';
  const fileType = artifact?.content.fileType ?? '';
  const versionKey = artifact ? artifactVersionKey(artifact) : null;
  const versionKeyRef = useRef<string | null>(versionKey);
  versionKeyRef.current = versionKey;

  useEffect(() => {
    loadedVersionRef.current = null;
    setStale(false);
    if (!artifactId) {
      setPreview(initialPreview);
      return;
    }

    const kind = getPreviewKind(fileName, fileType);
    if (kind === 'other') {
      setPreview({ ...initialPreview, kind });
      return;
    }

    const requestedVersion = versionKeyRef.current;
    let cancelled = false;
    setPreview({ ...initialPreview, kind, status: 'loading' });
    void readArtifact(artifactId, 'inline')
      .then(async (blob) => {
        if (cancelled) return;

        if (kind === 'text') {
          const truncated = blob.size > SESSION_FILE_TEXT_PREVIEW_MAX_BYTES;
          const boundedBlob = truncated ? blob.slice(0, SESSION_FILE_TEXT_PREVIEW_MAX_BYTES) : blob;
          const raw = await readBlobText(boundedBlob);
          if (cancelled) return;
          const text = getFileExt(fileName) === 'json' ? prettifyJsonText(raw) : raw;
          setPreview({
            kind,
            status: 'ready',
            contentUrl: null,
            text,
            truncated,
            errorMessage: null,
          });
          loadedVersionRef.current = requestedVersion;
          return;
        }

        setPreview({
          kind,
          status: 'ready',
          contentUrl: URL.createObjectURL(blob),
          text: null,
          truncated: false,
          errorMessage: null,
        });
        loadedVersionRef.current = requestedVersion;
      })
      .catch((cause: unknown) => {
        if (cancelled) return;
        setPreview({
          ...initialPreview,
          kind,
          status: 'error',
          errorMessage: cause instanceof Error ? cause.message : '预览加载失败',
        });
      });
    return () => {
      cancelled = true;
    };
    // versionKey 故意不进入依赖：轮询替换同一产物对象时保持当前预览，不用内容变化打断阅读。
  }, [artifactId, fileName, fileType, readArtifact, reloadNonce]);

  useEffect(() => {
    if (!versionKey || !loadedVersionRef.current) {
      setStale(false);
      return;
    }
    setStale(versionKey !== loadedVersionRef.current);
  }, [versionKey]);

  useEffect(() => {
    const contentUrl = preview.contentUrl;
    return () => {
      if (contentUrl) URL.revokeObjectURL(contentUrl);
    };
  }, [preview.contentUrl]);

  const reload = useCallback(() => {
    setReloadNonce((current) => current + 1);
  }, []);

  return { ...preview, stale, reload };
}
