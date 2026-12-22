/** @jest-environment jsdom */
import { useSessionFilePreview } from '@/pages/Workspace/hooks/useSessionFilePreview';
import { sessionFileService, type SessionFileView } from '@/services/workspace/sessionFileService';
import { renderPptxHTML } from '@/utils/pptxPreview';
import { act } from '@testing-library/react';
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

jest.mock('@/services/workspace/sessionFileService');
// 渲染器自身经 pptxPreview.test 的纯函数面覆盖;此处 automock 以绕开 fflate 动态 import
// 在 jest vm 下不可执行的限制,聚焦 hook 的状态编排。
jest.mock('@/utils/pptxPreview');

const fileOf = (name: string, mimeType = 'application/octet-stream'): SessionFileView => ({
  fileId: 'file-1',
  sessionId: 'group:round-1',
  name,
  mimeType,
  size: 9837,
  status: 'ready',
  ownerActorId: 'human_1',
  ownerKind: 'human',
  ownerName: '用户',
  sha256: null,
  createdAt: 0,
  updatedAt: 0,
});
const urlOf = (sessionId: string, fileId: string) =>
  `https://gateway.example/api/v1/collaboration/sessions/${encodeURIComponent(
    sessionId,
  )}/files/${fileId}/content?show=true`;

beforeEach(() => {
  jest.resetAllMocks();
  jest.mocked(sessionFileService.buildContentUrl).mockImplementation(urlOf);
  jest.mocked(sessionFileService.fetchContentBlob).mockResolvedValue({
    ok: true,
    data: { size: 2, text: async () => '{}' } as Blob,
  });
  jest.mocked(renderPptxHTML).mockResolvedValue('<!doctype html><p>slides</p>');
});

describe('useSessionFilePreview browser-loaded group files', () => {
  it.each(['说明.md', '数据.json', '配置.yaml', '日志.log', '代码.ts', '表格.csv'])(
    'previews %s through its URL without fetching or decoding bytes',
    (name) => {
      const file = fileOf(name);
      const { result } = renderHook(() => useSessionFilePreview(file));
      expect(result.current).toEqual({
        kind: 'text',
        status: 'ready',
        contentUrl: urlOf(file.sessionId, file.fileId),
        text: null,
        truncated: false,
        pptxHtml: null,
        errorMessage: null,
      });
      expect(sessionFileService.fetchContentBlob).not.toHaveBeenCalled();
    },
  );

  it('uses MIME to preview an extensionless structured-text file without JS reads', () => {
    const { result } = renderHook(() =>
      useSessionFilePreview(fileOf('数据', 'application/vnd.api+json; charset=utf-8')),
    );
    expect(result.current).toMatchObject({ kind: 'text', status: 'ready', text: null });
    expect(sessionFileService.fetchContentBlob).not.toHaveBeenCalled();
  });

  it('switches URLs and clears preview when a file becomes unsupported or unselected', () => {
    const { result, rerender } = renderHook(
      ({ file }: { file: SessionFileView | null }) => useSessionFilePreview(file),
      {
        initialProps: { file: fileOf('说明.md') as SessionFileView | null },
      },
    );
    const other = { ...fileOf('数据.json'), fileId: 'file-2', sessionId: 'other:round-2' };
    rerender({ file: other });
    expect(result.current).toMatchObject({
      status: 'ready',
      contentUrl: urlOf(other.sessionId, other.fileId),
      text: null,
    });
    rerender({ file: fileOf('压缩包.zip') });
    expect(result.current).toMatchObject({ status: 'unsupported', contentUrl: null, text: null });
    rerender({ file: null });
    expect(result.current).toMatchObject({ status: 'unsupported', contentUrl: null });
    expect(sessionFileService.fetchContentBlob).not.toHaveBeenCalled();
  });

  it.each([
    ['图片.png', 'image'],
    ['报告.pdf', 'pdf'],
    ['网页.html', 'html'],
    ['视频.mp4', 'video'],
  ])('preserves browser loading for %s', (name, kind) => {
    const { result } = renderHook(() => useSessionFilePreview(fileOf(name)));
    expect(result.current).toMatchObject({ kind, status: 'ready', text: null });
    expect(sessionFileService.fetchContentBlob).not.toHaveBeenCalled();
  });
});

describe('useSessionFilePreview pptx (客户端解析渲染分支)', () => {
  it('pptx 经 fetchContentBlob 全量拉取并渲染,产出 pptxHtml ready 态', async () => {
    const blob = { size: 2048 } as Blob;
    jest.mocked(sessionFileService.fetchContentBlob).mockResolvedValue({ ok: true, data: blob });
    jest.mocked(renderPptxHTML).mockResolvedValue('<!doctype html>slides-html');
    const file = fileOf('汇报.pptx');
    const { result } = renderHook(() => useSessionFilePreview(file));
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(sessionFileService.fetchContentBlob).toHaveBeenCalledWith(file.sessionId, file.fileId);
    expect(renderPptxHTML).toHaveBeenCalledWith(blob, '汇报.pptx');
    expect(result.current).toMatchObject({
      kind: 'pptx',
      status: 'ready',
      text: null,
      truncated: false,
      pptxHtml: '<!doctype html>slides-html',
      errorMessage: null,
    });
  });

  it('群内容链 403/404 拒绝 → 显式错误态,不产 pptxHtml', async () => {
    jest.mocked(sessionFileService.fetchContentBlob).mockResolvedValue({
      ok: false,
      error: { code: 'SESSION_FILE_DOWNLOAD_FORBIDDEN', friendlyMessage: '无权访问该文件。' },
    });
    const { result } = renderHook(() => useSessionFilePreview(fileOf('机密.pptx')));
    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current).toMatchObject({
      kind: 'pptx',
      status: 'error',
      pptxHtml: null,
      errorMessage: '无权访问该文件。',
    });
  });

  it('解析抛错(压缩包损坏)→ 收敛显式错误态', async () => {
    jest.mocked(sessionFileService.fetchContentBlob).mockResolvedValue({
      ok: true,
      data: { size: 4 } as Blob,
    });
    jest.mocked(renderPptxHTML).mockRejectedValue(new Error('bad zip'));
    const { result } = renderHook(() => useSessionFilePreview(fileOf('坏文件.pptx')));
    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current).toMatchObject({
      kind: 'pptx',
      status: 'error',
      pptxHtml: null,
      errorMessage: '预览解析失败，请下载后查看。',
    });
  });

  it('快速切换文件:在途 pptx 结果不回写(切走后旧 promise 被丢弃)', async () => {
    let resolveA: (value: { ok: true; data: Blob }) => void = () => {};
    jest.mocked(sessionFileService.fetchContentBlob).mockReturnValue(
      new Promise<{ ok: true; data: Blob }>((resolve) => {
        resolveA = resolve;
      }),
    );
    const { result, rerender } = renderHook(
      ({ file }: { file: SessionFileView | null }) => useSessionFilePreview(file),
      { initialProps: { file: fileOf('A汇报.pptx') as SessionFileView | null } },
    );
    expect(result.current.status).toBe('loading');
    // 切到 B(md,URL 导航 ready)
    rerender({ file: fileOf('B说明.md') });
    expect(result.current).toMatchObject({ kind: 'text', status: 'ready', pptxHtml: null });
    // A 的在途结果此时才返回 → 被取消守卫丢弃,界面仍为 B
    await act(async () => {
      resolveA({ ok: true, data: { size: 10 } as Blob });
      await Promise.resolve();
    });
    expect(result.current).toMatchObject({ kind: 'text', status: 'ready', text: null });
    expect(result.current.pptxHtml).toBeNull();
  });
});
