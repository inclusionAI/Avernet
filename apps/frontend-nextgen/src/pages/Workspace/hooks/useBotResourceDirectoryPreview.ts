/** useBotResourceDirectoryPreview — 会话抽屉「Bot 资源目录」Tab 下钻预览的数据源
 *  （2026-12-04 验收：目录预览与「会话资源」统一为同一下钻 PreviewPane，替代原
 *  ResourcePreviewDrawer 悬浮抽屉——门禁/容器/头部操作/富渲染一次对齐）。
 *
 * 目录预览 API 能力有限（图片 blob + 服务端文本），门禁先行：
 *   - isImageResourcePath 命中 → 图片走下载 blob → objectURL（<img> 直载）；
 *   - getPreviewKind 判定为文本 → 服务端 preview API 返回内容自绘
 *     （md 富渲染 / json 美化缩进由共享 PreviewBody 承担，无需本层感知）；
 *   - 其余类型（视频/pdf/html/二进制等）不发起请求，直接 unsupported——
 *     目录 API 暂无对应内容链路，行按钮侧同口径禁用（getResourceDirectoryPreviewDisabledReason）。
 *
 * 依赖口径：path/name 为原始值；preview 为 useBotSessionBotResources 内的 useCallback
 * （随 botId/ownerId/scope 变化），不接收整包数据源对象——其返回值每渲染新建引用，
 * 入 effect 依赖会无限重拉。
 */
import type { BotEditorResourcePreview } from '@/domain/botEditor';
import { isImageResourcePath } from '@/services/botWorkshop/resourcePreview';
import { getPreviewKind } from '@/services/workspace/sessionFileUtils';
import type { SessionFilePreviewState } from '@/pages/Workspace/hooks/useSessionFilePreview';
import { useEffect, useState } from 'react';

const INITIAL_STATE: SessionFilePreviewState = {
  kind: 'other',
  status: 'unsupported',
  contentUrl: null,
  text: null,
  truncated: false,
  pptxHtml: null,
  errorMessage: null,
};

/** 目录文件预览门禁（行禁用态与请求前拦截共用同一口径）：可预览返回 undefined，否则返回禁用原因。 */
export function getResourceDirectoryPreviewDisabledReason(name: string, path: string): string | undefined {
  if (isImageResourcePath(path) || getPreviewKind(name) === 'text') return undefined;
  return '该文件类型暂不支持预览';
}

/** 目录文件下钻预览：path 为 null 时静止；切换 path 即重新拉取，图片 objectURL 在清理时回收。 */
export function useBotResourceDirectoryPreview(
  path: string | null,
  name: string,
  preview: ((path: string) => Promise<BotEditorResourcePreview>) | null,
): SessionFilePreviewState {
  const [state, setState] = useState<SessionFilePreviewState>(INITIAL_STATE);

  useEffect(() => {
    if (!path || !name || !preview) {
      setState(INITIAL_STATE);
      return;
    }
    const kind = getPreviewKind(name);
    if (getResourceDirectoryPreviewDisabledReason(name, path)) {
      // 门禁应已在行按钮侧拦截；此处兜底（如直接回调进入），不再发起请求。
      setState(INITIAL_STATE);
      return;
    }
    let cancelled = false;
    let objectUrl: string | null = null;
    setState({ ...INITIAL_STATE, kind, status: 'loading' });
    preview(path)
      .then((result) => {
        if (cancelled) return;
        if (result.kind === 'image') {
          objectUrl = URL.createObjectURL(result.blob);
          setState({ kind: 'image', status: 'ready', contentUrl: objectUrl, text: null, truncated: false, pptxHtml: null, errorMessage: null });
        } else {
          setState({ kind: 'text', status: 'ready', contentUrl: null, text: result.content, truncated: false, pptxHtml: null, errorMessage: null });
        }
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setState({
          kind,
          status: 'error',
          contentUrl: null,
          text: null,
          truncated: false,
          pptxHtml: null,
          errorMessage: error instanceof Error ? error.message : '预览加载失败，请稍后重试或下载文件查看。',
        });
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [path, name, preview]);

  return state;
}
