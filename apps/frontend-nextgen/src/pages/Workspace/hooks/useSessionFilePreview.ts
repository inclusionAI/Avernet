import type { SessionFileView } from '@/services/workspace/sessionFileService';
import { sessionFileService } from '@/services/workspace/sessionFileService';
import { getPreviewKind, type SessionFilePreviewKind } from '@/services/workspace/sessionFileUtils';
import { renderPptxHTML } from '@/utils/pptxPreview';
import { useEffect, useState } from 'react';

export interface SessionFilePreviewState {
  kind: SessionFilePreviewKind;
  status: 'unsupported' | 'loading' | 'ready' | 'error';
  /** 供 <img> / <iframe> 标签直接加载的内容地址，部署态优先直连网关。 */
  contentUrl: string | null;
  /** 兼容共享预览组件的自绘文本字段；群文件由标签加载，此字段保持 null。 */
  text: string | null;
  /** 自绘文本截断标记；群文件标签预览保持 false。 */
  truncated: boolean;
  /** pptx 客户端解析出的 HTML 文档串（喂 <iframe srcDoc>）；仅 kind='pptx' 时非 null。 */
  pptxHtml: string | null;
  errorMessage: string | null;
}

const initialState: SessionFilePreviewState = {
  kind: 'other',
  status: 'unsupported',
  contentUrl: null,
  text: null,
  truncated: false,
  pptxHtml: null,
  errorMessage: null,
};

/** 构造群文件的浏览器预览地址，其余 kind 交给标签导航不在 JavaScript 中读取内容。 */
export function useSessionFilePreview(file: SessionFileView | null): SessionFilePreviewState {
  const [state, setState] = useState<SessionFilePreviewState>(initialState);
  const fileId = file?.fileId ?? null;
  const sessionId = file?.sessionId ?? null;
  const name = file?.name ?? '';
  const mimeType = file?.mimeType ?? '';

  useEffect(() => {
    if (!fileId || !sessionId) {
      setState(initialState);
      return;
    }
    const kind = getPreviewKind(name, mimeType);
    if (kind === 'other') {
      setState({ ...initialState, kind });
      return;
    }
    const contentUrl = sessionFileService.buildContentUrl(sessionId, fileId);
    if (kind !== 'pptx') {
      // 文本也交给 iframe 导航加载：show=true 仍可能 302 到存储；fetch 读取会受最终响应 CORS 限制。
      setState({ ...initialState, kind, status: 'ready', contentUrl });
      return;
    }
    // .pptx 是唯一例外：无法走导航渲染,必须 fetch 字节解 ZIP(老前端同路数,线上已验证)。
    // 经既有下载链 fetchContentBlob(同源网关 + credentials);fetch 或解析失败收敛显式
    // 错误态,下载按钮兜底。取消守卫防切换文件后过期结果回写。
    let cancelled = false;
    setState({ ...initialState, kind, status: 'loading', contentUrl });
    void sessionFileService
      .fetchContentBlob(sessionId, fileId)
      .then(async (result) => {
        if (cancelled) return;
        if (!result.ok) {
          setState({
            ...initialState,
            kind,
            status: 'error',
            contentUrl,
            pptxHtml: null,
            errorMessage: result.error.friendlyMessage,
          });
          return;
        }
        const html = await renderPptxHTML(result.data, name);
        if (cancelled) return;
        setState({ kind, status: 'ready', contentUrl, text: null, truncated: false, pptxHtml: html, errorMessage: null });
      })
      .catch(() => {
        if (cancelled) return;
        setState({
          ...initialState,
          kind,
          status: 'error',
          contentUrl,
          pptxHtml: null,
          errorMessage: '预览解析失败，请下载后查看。',
        });
      });
    return () => {
      cancelled = true;
    };
  }, [fileId, sessionId, name, mimeType]);

  return state;
}
