/** @jest-environment jsdom */
import { PreviewPane } from '@/pages/Workspace/components/GroupChatPane/SessionFilesPreviewPane';
import type { SessionFilePreviewState } from '@/pages/Workspace/hooks/useSessionFilePreview';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

function textPreview(overrides: Partial<SessionFilePreviewState> = {}): SessionFilePreviewState {
  return {
    kind: 'text',
    status: 'ready',
    contentUrl: null,
    text: null,
    truncated: false,
    errorMessage: null,
    ...overrides,
  };
}

describe('SessionFilesPreviewPane（预览体渲染）', () => {
  it('md 文本渲染为富文本：标题与粗体元素生成（markdown-it 生效）', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '说明文档.md', size: 1024 }}
        filesStateEmpty={false}
        preview={textPreview({ text: '# 部署手册\n\n发布前需 **回归测试**。' })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    // markdown 语法渲染成结构化元素，而非源码原文。
    expect(container.querySelector('h1')?.textContent).toBe('部署手册');
    expect(container.querySelector('strong')?.textContent).toBe('回归测试');
    // 源码标记不应原样出现。
    expect(screen.queryByText('# 部署手册')).not.toBeInTheDocument();
  });

  it('md 文本的原始 HTML 只显示为文本，事件属性不能进入 DOM', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '不可信说明.md', size: 1024 }}
        filesStateEmpty={false}
        preview={textPreview({ text: '<script>alert(1)</script><img src=x onerror="alert(2)">' })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );

    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img[onerror]')).toBeNull();
  });

  it('非 md 文本走等宽 pre 原文展示（txt/log/json 等）', () => {
    render(
      <PreviewPane
        file={{ name: '运行日志.log', size: 512 }}
        filesStateEmpty={false}
        preview={textPreview({ text: '2026-09-15 10:00:00 INFO boot ok' })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    expect(screen.getByTestId('session-files-plain-text')).toHaveTextContent('2026-09-15 10:00:00 INFO boot ok');
  });

  it('JSON 文件默认全展开渲染为层级树，节点按层缩进', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '数据.json', size: 1024 }}
        filesStateEmpty={false}
        preview={textPreview({
          text: JSON.stringify({ user: { name: 'ada', tags: ['x', 'y'] }, ok: true }, null, 2),
        })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );

    expect(screen.getByTestId('json-tree')).toBeInTheDocument();
    // 默认全部展开：深层值无需点击即可见。
    expect(screen.getByText('"ada"')).toBeInTheDocument();
    expect(screen.getByText('"x"')).toBeInTheDocument();
    expect(screen.queryByTestId('json-tree-raw')).toBeNull();

    const root = container.querySelector('[data-node-path="$"]');
    const user = container.querySelector('[data-node-path="$/user"]');
    const name = container.querySelector('[data-node-path="$/user/name"]');
    expect(root).toHaveAttribute('aria-level', '1');
    expect(user).toHaveAttribute('aria-level', '2');
    expect(name).toHaveAttribute('aria-level', '3');
    expect((name as HTMLElement).style.paddingLeft).toBe('32px');
  });

  it('JSON 任意层级节点可独立收起/展开，兄弟节点不受影响', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '数据.json', size: 1024 }}
        filesStateEmpty={false}
        preview={textPreview({
          text: JSON.stringify({ user: { name: 'ada' }, ok: true }, null, 2),
        })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );

    const userNode = container.querySelector('[data-node-path="$/user"]');
    expect(userNode).toHaveAttribute('aria-expanded', 'true');

    fireEvent.click(screen.getByRole('button', { name: '收起 user' }));
    expect(screen.queryByText('"ada"')).not.toBeInTheDocument();
    expect(userNode).toHaveAttribute('aria-expanded', 'false');
    // 兄弟节点（ok）仍在。
    expect(screen.getByText('true')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '展开 user' }));
    expect(screen.getByText('"ada"')).toBeInTheDocument();
    expect(userNode).toHaveAttribute('aria-expanded', 'true');
  });

  it('JSON 支持一键全部展开与一键全部收起', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '嵌套.json', size: 2048 }}
        filesStateEmpty={false}
        preview={textPreview({
          text: JSON.stringify({ a: { b: { c: 'deep-value' } }, list: [{ d: 2 }] }, null, 2),
        })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );

    const rootNode = container.querySelector('[data-node-path="$"]');
    expect(rootNode).toHaveAttribute('aria-expanded', 'true');

    fireEvent.click(screen.getByRole('button', { name: '全部收起' }));
    expect(screen.queryByText('"deep-value"')).not.toBeInTheDocument();
    expect(rootNode).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(screen.getByRole('button', { name: '全部展开' }));
    expect(screen.getByText('"deep-value"')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(rootNode).toHaveAttribute('aria-expanded', 'true');
  });

  it('空对象/空数组与数组节点可正确展示并独立收起', () => {
    render(
      <PreviewPane
        file={{ name: '边界.json', size: 512 }}
        filesStateEmpty={false}
        preview={textPreview({
          text: JSON.stringify({ emptyObj: {}, emptyArr: [], list: [{ id: 1 }, 'x'] }, null, 2),
        })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );

    expect(screen.getByText('{}（空对象）')).toBeInTheDocument();
    expect(screen.getByText('[]（空数组）')).toBeInTheDocument();
    expect(screen.getByText('1')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '收起 list' }));
    expect(screen.queryByText('1')).not.toBeInTheDocument();
    expect(screen.queryByText('[1]')).not.toBeInTheDocument();
    // 兄弟空对象/空数组不受影响。
    expect(screen.getByText('{}（空对象）')).toBeInTheDocument();
    expect(screen.getByText('[]（空数组）')).toBeInTheDocument();
  });

  it('非法 JSON 回退为原始平铺文本，不渲染树', () => {
    const raw = '{"broken": ';
    render(
      <PreviewPane
        file={{ name: '损坏.json', size: 32 }}
        filesStateEmpty={false}
        preview={textPreview({ text: raw })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );

    expect(screen.getByTestId('json-tree-raw').textContent).toBe(raw);
    expect(screen.queryByTestId('json-tree')).toBeNull();
  });

  it('截断提示：内容超 512KB 被截断时提示下载查看全文', () => {
    render(
      <PreviewPane
        file={{ name: '大数据.json', size: 1024 * 1024 }}
        filesStateEmpty={false}
        preview={textPreview({ text: '{"a":1}', truncated: true })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    expect(screen.getByText(/内容较长，仅显示部分/)).toBeInTheDocument();
  });

  it('PDF 仍走浏览器 iframe（守护：二进制类不进自绘路径）', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '分析报告.pdf', size: 2048 }}
        filesStateEmpty={false}
        preview={{
          kind: 'pdf',
          status: 'ready',
          contentUrl: 'https://gw.example/file.pdf',
          text: null,
          truncated: false,
          errorMessage: null,
        }}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    expect(container.querySelector('iframe')).toBeInTheDocument();
  });

  it('视频类型：内嵌播放器（video 标签带 controls）+ 视频徽标', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '演示录屏.mp4', size: 4096 }}
        filesStateEmpty={false}
        preview={{
          kind: 'video',
          status: 'ready',
          contentUrl: 'https://gw.example/file.mp4',
          text: null,
          truncated: false,
          errorMessage: null,
        }}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    const video = container.querySelector('video');
    expect(video).toBeInTheDocument();
    expect(video).toHaveAttribute('controls');
    expect(video).toHaveAttribute('src', 'https://gw.example/file.mp4');
    expect(screen.getByText('视频')).toBeInTheDocument();
  });

  it('网页类型：沙箱 iframe 渲染（sandbox 限制脚本执行）', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '落地页.html', size: 2048 }}
        filesStateEmpty={false}
        preview={{
          kind: 'html',
          status: 'ready',
          contentUrl: 'https://gw.example/page.html',
          text: null,
          truncated: false,
          errorMessage: null,
        }}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    const iframe = container.querySelector('iframe');
    expect(iframe).toBeInTheDocument();
    expect(iframe).toHaveAttribute('src', 'https://gw.example/page.html');
    expect(iframe).toHaveAttribute('sandbox', '');
    expect(screen.getByText('网页')).toBeInTheDocument();
  });

  it('引用按钮可选：传 onReference 渲染并透传，不传不渲染（群聊侧零影响）', () => {
    const onReference = jest.fn();

    // 不传 onReference（群聊 / 回归守护）：预览头无「引用」。
    const { rerender } = render(
      <PreviewPane
        file={{ name: '说明文档.md', size: 1024 }}
        filesStateEmpty={false}
        preview={textPreview({ text: 'x' })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    expect(screen.queryByRole('button', { name: '引用' })).not.toBeInTheDocument();

    // 传 onReference（单聊副屏）：渲染「引用」并透传点击。
    rerender(
      <PreviewPane
        file={{ name: '说明文档.md', size: 1024 }}
        filesStateEmpty={false}
        preview={textPreview({ text: 'x' })}
        onDownload={jest.fn()}
        onReference={onReference}
        onBack={jest.fn()}
      />,
    );
    const refBtn = screen.getByRole('button', { name: '引用' });
    fireEvent.click(refBtn);
    expect(onReference).toHaveBeenCalledTimes(1);
  });
});

describe('group text URL preview', () => {
  it.each(['说明.md', '配置.json', '服务.yaml', '样式.scss', 'Dockerfile'])(
    'navigates %s inside a fully sandboxed iframe',
    (name) => {
      const onDownload = jest.fn();
      const onBack = jest.fn();
      const contentUrl = 'https://gateway.example/content?show=true';
      const { container } = render(
        <PreviewPane
          file={{ name, size: 9837 }}
          filesStateEmpty={false}
          preview={textPreview({ contentUrl })}
          onDownload={onDownload}
          onBack={onBack}
        />,
      );
      const iframe = screen.getByTitle(name);
      expect(iframe).toHaveAttribute('src', contentUrl);
      expect(iframe).toHaveAttribute('sandbox', '');
      expect(iframe).not.toHaveAttribute('srcdoc');
      expect(container.querySelector('pre')).toBeNull();
      expect(screen.queryByText('该文件类型暂不支持预览')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: '下载' }));
      fireEvent.click(screen.getByRole('button', { name: '返回文件列表' }));
      expect(onDownload).toHaveBeenCalledTimes(1);
      expect(onBack).toHaveBeenCalledTimes(1);
    },
  );

  it('preserves supplied Bot Markdown even when a content URL is also available', () => {
    const { container } = render(
      <PreviewPane
        file={{ name: '说明.md', size: 100 }}
        filesStateEmpty={false}
        preview={textPreview({ contentUrl: 'https://gateway.example/content', text: '# Bot 原有预览' })}
        onDownload={jest.fn()}
        onBack={jest.fn()}
      />,
    );
    expect(screen.getByRole('heading', { name: 'Bot 原有预览' })).toBeInTheDocument();
    expect(container.querySelector('iframe')).toBeNull();
  });
});
