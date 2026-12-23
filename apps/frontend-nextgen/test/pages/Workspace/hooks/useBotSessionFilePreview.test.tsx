/** @jest-environment jsdom */
import { useBotSessionFilePreview } from '@/pages/Workspace/hooks/useBotSessionFilePreview';
import type { BotSessionFileView } from '@/services/workspace/botSessionFileService';
import { botSessionFileService } from '@/services/workspace/botSessionFileService';
import { renderPptxHTML } from '@/utils/pptxPreview';
import { act } from '@testing-library/react';
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

jest.mock('@/services/workspace/botSessionFileService');
// 渲染器自身经 pptxPreview.test 的纯函数面覆盖;此处 automock 以绕开 fflate 动态 import
// 在 jest vm 下不可执行的限制,聚焦 hook 的状态编排。
jest.mock('@/utils/pptxPreview');

const fileOf = (displayName: string): BotSessionFileView => ({
  resourceId: 'res-1',
  displayName,
  status: 'ready',
  sizeBytes: 9837,
  errorCode: null,
  creatorType: 'user',
  creatorName: '用户',
  createdAt: null,
});

const params = {
  botId: 'bot-1',
  sessionId: 'session-1',
  userId: 'user-1',
};

beforeEach(() => {
  jest.resetAllMocks();
  jest
    .mocked(botSessionFileService.fetchBlob)
    .mockResolvedValue({ ok: true, data: { size: 8, text: async () => 'hi' } as Blob });
  jest.mocked(renderPptxHTML).mockResolvedValue('<!doctype html><p>slides</p>');
});

describe('useBotSessionFilePreview pptx (单聊客户端解析渲染分支)', () => {
  it('pptx 经既有 fetchBlob 位参链全量拉取并渲染,产出 pptxHtml ready 态', async () => {
    const blob = { size: 20480 } as Blob;
    jest.mocked(botSessionFileService.fetchBlob).mockResolvedValue({ ok: true, data: blob });
    jest.mocked(renderPptxHTML).mockResolvedValue('<!doctype html>单聊-slides');
    const { result } = renderHook(() => useBotSessionFilePreview(fileOf('方案汇报.pptx'), params));
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(botSessionFileService.fetchBlob).toHaveBeenCalledWith(
      params.botId,
      params.sessionId,
      'res-1',
      params.userId,
      undefined,
      'inline',
      undefined,
      undefined,
      undefined,
    );
    expect(renderPptxHTML).toHaveBeenCalledWith(blob, '方案汇报.pptx');
    expect(result.current).toMatchObject({
      kind: 'pptx',
      status: 'ready',
      text: null,
      truncated: false,
      pptxHtml: '<!doctype html>单聊-slides',
      errorMessage: null,
    });
  });

  it('内容链拒绝(如无权)→ 显式错误态,不产 pptxHtml', async () => {
    jest.mocked(botSessionFileService.fetchBlob).mockResolvedValue({
      ok: false,
      error: { code: 'FORBIDDEN', friendlyMessage: '无权访问该文件。' },
    });
    const { result } = renderHook(() => useBotSessionFilePreview(fileOf('机密.pptx'), params));
    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current).toMatchObject({
      kind: 'pptx',
      status: 'error',
      pptxHtml: null,
      errorMessage: '无权访问该文件。',
    });
  });

  it('解析抛错(压缩包损坏)→ 收敛显式错误态', async () => {
    jest.mocked(renderPptxHTML).mockRejectedValue(new Error('bad zip'));
    const { result } = renderHook(() => useBotSessionFilePreview(fileOf('坏文件.pptx'), params));
    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current).toMatchObject({
      kind: 'pptx',
      status: 'error',
      pptxHtml: null,
      errorMessage: '预览解析失败，请下载后查看。',
    });
  });

  it('快速切换文件:在途 pptx 结果不回写,旧 promise 被取消守卫丢弃', async () => {
    let resolveA!: (value: { ok: true; data: Blob }) => void;
    // 首个调用(pptx A)挂起;切到 B 后 text 分支同样走 fetchBlob,次调即答。
    jest
      .mocked(botSessionFileService.fetchBlob)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveA = resolve;
          }) as ReturnType<typeof botSessionFileService.fetchBlob>,
      )
      .mockResolvedValue({ ok: true, data: { size: 2, text: async () => '# B' } as Blob });
    const { result, rerender } = renderHook(
      ({ file }: { file: BotSessionFileView | null }) => useBotSessionFilePreview(file, params),
      { initialProps: { file: fileOf('A汇报.pptx') as BotSessionFileView | null } },
    );
    expect(result.current.status).toBe('loading');
    // 切到 B(md 文本)
    rerender({ file: fileOf('B说明.md') });
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(result.current.pptxHtml).toBeNull();
    // A 的在途结果此时才返回 → 界面仍为 B,不串台
    await act(async () => {
      resolveA({ ok: true, data: { size: 10 } as Blob });
      await Promise.resolve();
    });
    expect(result.current).toMatchObject({ kind: 'text', status: 'ready' });
    expect(result.current.pptxHtml).toBeNull();
  });

  it('回归守护:.ppt(OLE)与其余 office 二进制不进 pptx 分支,保持 unsupported', () => {
    const { result } = renderHook(() => useBotSessionFilePreview(fileOf('旧版.ppt'), params));
    expect(result.current).toMatchObject({ kind: 'other', status: 'unsupported' });
    expect(botSessionFileService.fetchBlob).not.toHaveBeenCalled();
  });
});
