/** @jest-environment jsdom */
import type { BotEditorResource } from '@/domain/botEditor';
import { BotSessionFilesPanel } from '@/pages/Workspace/components/BotSessionFiles/BotSessionFilesPanel';
import type { BotSessionFileView } from '@/services/workspace/botSessionFileService';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

jest.mock('@/pages/Workspace/hooks/useBotSessionFilePreview', () => ({
  useBotSessionFilePreview: () => ({ kind: 'other', status: 'unsupported' }),
}));

const readyFiles: BotSessionFileView[] = [
  {
    resourceId: 'r1',
    displayName: '手法还原结果.json',
    sizeBytes: 2048,
    status: 'ready',
    errorCode: null,
    creatorType: null,
    creatorName: null,
    createdAt: null,
  },
];

const baseProps = {
  readyFiles,
  isLoadingList: false,
  botId: 'bot-1',
  sessionId: 's1',
  userId: 'u1',
  ownerId: 'u1',
  onClose: jest.fn(),
  onUploadClick: jest.fn(),
  onOpen: jest.fn(),
  onDelete: jest.fn(),
  onDownload: jest.fn(),
  onReference: jest.fn(),
};

describe('BotSessionFilesPanel（单聊「资源管理」右侧副屏）', () => {
  it('副屏容器语义：统一面板头（标题「资源管理」+ 关闭按钮），无 Modal 弹窗语义', () => {
    render(<BotSessionFilesPanel {...baseProps} />);

    expect(screen.getByRole('heading', { name: '资源管理' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '关闭资源管理面板' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('列表视图常驻（筛选条 + 上传文件 + 单聊特有「引用到输入框」行操作），初始无预览', () => {
    render(<BotSessionFilesPanel {...baseProps} />);

    expect(screen.getByRole('button', { name: '全部' })).toBeInTheDocument();
    expect(screen.getAllByText('手法还原结果.json').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole('button', { name: '上传文件' })).toBeInTheDocument();
    // 单聊特有：引用到输入框（群聊面板无此项）。
    expect(screen.getByRole('button', { name: '引用到输入框' })).toBeInTheDocument();
    // 下钻模式：打开即纯列表，无预览占位。
    expect(screen.queryByTestId('session-files-preview')).not.toBeInTheDocument();
    expect(screen.queryByText('选择一个文件开始预览')).not.toBeInTheDocument();
  });

  it('下钻交互：点击文件行本体直接进入预览视图，行内「预览」按钮入口保留', () => {
    render(<BotSessionFilesPanel {...baseProps} />);

    // 直接点击文件名（行本体）→ 下钻到预览视图（2026-10-12 验收拍板，
    // 替代原「行本体纯展示、仅预览图标可下钻」的交互）。
    fireEvent.click(screen.getAllByText('手法还原结果.json')[0]);
    expect(screen.getByTestId('session-files-preview')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '返回文件列表' })).toBeInTheDocument();
    // 合并头契约：预览头同时承载返回导航与文件操作（单聊无分享，含引用/下载）。
    expect(screen.getByRole('button', { name: '引用' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '下载' })).toBeInTheDocument();

    // 返回 → 回到列表视图，行内 [预览] 按钮（操作组首位）仍可下钻。
    fireEvent.click(screen.getByRole('button', { name: '返回文件列表' }));
    expect(screen.getByRole('button', { name: '全部' })).toBeInTheDocument();
    expect(screen.queryByTestId('session-files-preview')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '预览文件 手法还原结果.json' }));
    expect(screen.getByTestId('session-files-preview')).toBeInTheDocument();
  });

  it('预览视图引用：点击「引用」按钮透传 onReference（关闭面板/插入输入框由上层处理）', () => {
    const onReference = jest.fn();
    render(<BotSessionFilesPanel {...baseProps} onReference={onReference} />);

    fireEvent.click(screen.getAllByText('手法还原结果.json')[0]);
    fireEvent.click(screen.getByRole('button', { name: '引用' }));
    expect(onReference).toHaveBeenCalledTimes(1);
  });

  it('不可预览类型：预览按钮禁用并提示原因，点击不下钻；.pptx 放行', () => {
    const files: BotSessionFileView[] = [
      {
        resourceId: 'r1',
        displayName: '手法还原结果.json',
        sizeBytes: 2048,
        status: 'ready',
        errorCode: null,
        creatorType: null,
        creatorName: null,
        createdAt: null,
      },
      {
        resourceId: 'r2',
        displayName: '打包资料.zip',
        sizeBytes: 4096,
        status: 'ready',
        errorCode: null,
        creatorType: null,
        creatorName: null,
        createdAt: null,
      },
      {
        resourceId: 'r3',
        displayName: '方案汇报.pptx',
        sizeBytes: 512 * 1024,
        status: 'ready',
        errorCode: null,
        creatorType: null,
        creatorName: null,
        createdAt: null,
      },
    ];
    render(<BotSessionFilesPanel {...baseProps} readyFiles={files} />);

    // 非图片/PDF/文本白名单类型：预览按钮携带禁用语义与原因提示。
    // 采用 aria-disabled 模式（非原生 disabled）：禁用态仍需 hover 出 Tooltip
    // 提示原因，而原生 disabled button 不派发 pointer 事件会让 Tooltip 失效。
    const disabledBtn = screen.getByRole('button', { name: '预览文件 打包资料.zip（该文件类型暂不支持预览）' });
    expect(disabledBtn).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(disabledBtn);
    expect(screen.queryByTestId('session-files-preview')).not.toBeInTheDocument();

    // .pptx（change add-pptx-session-file-preview）：预览按钮放行，不带禁用原因提示。
    const pptxBtn = screen.getByRole('button', { name: '预览文件 方案汇报.pptx' });
    expect(pptxBtn).not.toHaveAttribute('aria-disabled');

    // 可预览类型：按钮名不带禁用提示，无禁用语义，点击仍可下钻。
    const enabledBtn = screen.getByRole('button', { name: '预览文件 手法还原结果.json' });
    expect(enabledBtn).not.toHaveAttribute('aria-disabled');
    fireEvent.click(enabledBtn);
    expect(screen.getByTestId('session-files-preview')).toBeInTheDocument();
  });

  it('不可预览类型：行本体也保持纯展示，点击文件名不下钻', () => {
    const files: BotSessionFileView[] = [
      {
        resourceId: 'r2',
        displayName: '打包资料.zip',
        sizeBytes: 4096,
        status: 'ready',
        errorCode: null,
        creatorType: null,
        creatorName: null,
        createdAt: null,
      },
    ];
    render(<BotSessionFilesPanel {...baseProps} readyFiles={files} />);

    // 行本体非可预览文件时仍为纯展示容器：点击无动作，无重复入口制造「能预览」假象。
    fireEvent.click(screen.getAllByText('打包资料.zip')[0]);
    expect(screen.queryByTestId('session-files-preview')).not.toBeInTheDocument();
  });

  it('类型筛选（2026-12-04 验收：Segmented 分段控件）：按大类动态生成，点击后仅展示该类文件', () => {
    const files: BotSessionFileView[] = [
      {
        resourceId: 'r1',
        displayName: '手法还原结果.json',
        sizeBytes: 2048,
        status: 'ready',
        errorCode: null,
        creatorType: null,
        creatorName: null,
        createdAt: null,
      },
      {
        resourceId: 'r2',
        displayName: '说明文档.md',
        sizeBytes: 1024,
        status: 'ready',
        errorCode: null,
        creatorType: null,
        creatorName: null,
        createdAt: null,
      },
      {
        resourceId: 'r3',
        displayName: '打包资料.zip',
        sizeBytes: 4096,
        status: 'ready',
        errorCode: null,
        creatorType: null,
        creatorName: null,
        createdAt: null,
      },
    ];
    render(<BotSessionFilesPanel {...baseProps} readyFiles={files} />);

    // Segmented 分段控件（role=group + aria-pressed 按钮，无计数装饰）：全部 + 实际存在的大类。
    expect(screen.getByRole('group', { name: '资源类型筛选' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '全部' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '代码' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '文档' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '其他' })).toBeInTheDocument();

    // 点击「代码」→ 选中态转移，且仅显示 json，文档与压缩不显示。
    fireEvent.click(screen.getByRole('button', { name: '代码' }));
    expect(screen.getByRole('button', { name: '代码' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '全部' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByText('手法还原结果.json')).toBeInTheDocument();
    expect(screen.queryByText('说明文档.md')).not.toBeInTheDocument();
    expect(screen.queryByText('打包资料.zip')).not.toBeInTheDocument();
  });

  it('文件行统一模型：两行结构（文件名 + 大小元数据行），操作按钮悬停显现', () => {
    render(<BotSessionFilesPanel {...baseProps} />);

    // 单聊次行元数据：暂缺上传者/时间（后端接口未返回），仅展示大小——
    // 设计稿（artboard-008）为「风太 · 09/15 14:22 · 7.0KB」，后端补齐字段后本行扩充。
    expect(screen.getByText('2.0 KB')).toBeInTheDocument();
    // 行操作对齐设计稿：静息隐藏、悬停/聚焦显现（常驻挂载 opacity 切换，无布局位移，
    // 也无 pointer-events 切换——后者才是 Tooltip 闪烁缺陷的历史对策）。
    const actions = screen.getByRole('button', { name: '下载文件' }).parentElement;
    expect(actions?.className).toContain('opacity-0');
    expect(actions?.className).toContain('group-hover:opacity-100');
    expect(actions?.className).not.toContain('pointer-events-none');
  });

  it('副屏保持打开时切换会话：再次触发列表刷新（避免清空后不重载）', () => {
    const onOpen = jest.fn();
    const { rerender } = render(<BotSessionFilesPanel {...baseProps} onOpen={onOpen} />);

    // 副屏挂载 == 打开，触发一次刷新。
    expect(onOpen).toHaveBeenCalledTimes(1);

    // 副屏未关闭、组件不卸载时切换会话：sessionId 变化应再次触发刷新
    // （修复回归点：切会话后列表被 resetForSession 清空，若刷新只在挂载时触发一次，
    //   新会话文件列表将永远不加载）。
    rerender(<BotSessionFilesPanel {...baseProps} sessionId="s2" onOpen={onOpen} />);
    expect(onOpen).toHaveBeenCalledTimes(2);

    // 同一会话内的无关重渲染（如列表数据更新）不重复触发刷新。
    rerender(
      <BotSessionFilesPanel
        {...baseProps}
        sessionId="s2"
        readyFiles={[
          {
            resourceId: 'r9',
            displayName: '新会话文件.json',
            sizeBytes: 512,
            status: 'ready',
            errorCode: null,
            creatorType: null,
            creatorName: null,
            createdAt: null,
          },
        ]}
        onOpen={onOpen}
      />,
    );
    expect(onOpen).toHaveBeenCalledTimes(2);
  });
});

describe('BotSessionFilesPanel「Bot 资源目录」Tab（openspec add-chat-drawer-bot-resource-tab）', () => {
  const directoryResources: BotEditorResource[] = [
    { path: 'AGENTS.md', parentPath: '', name: 'AGENTS.md', type: 'file' },
    { path: 'docs', parentPath: '', name: 'docs', type: 'folder' },
  ];
  /** 只读树数据源 mock：面板只消费结果形状，不感知 hook 细节。 */
  const botResources = {
    resources: directoryResources,
    loadingPaths: [] as string[],
    loadedPaths: [''],
    errors: {} as Record<string, string>,
    rootReady: true,
    hidden: false,
    loadDirectory: jest.fn().mockResolvedValue(undefined),
    retry: jest.fn().mockResolvedValue(undefined),
    preview: jest.fn().mockResolvedValue({ kind: 'text' as const, content: '# hi', contentType: 'text/markdown' }),
    download: jest.fn().mockResolvedValue(undefined),
    copyPath: jest.fn().mockResolvedValue(undefined),
  };

  it('未传 tab 数据源（好友 Bot / 不支持文件能力）不渲染来源 Tab，会话视图原样', () => {
    render(<BotSessionFilesPanel {...baseProps} />);
    expect(screen.queryByRole('tablist', { name: '资源来源' })).not.toBeInTheDocument();
    expect(screen.getAllByText('手法还原结果.json').length).toBeGreaterThanOrEqual(1);
  });

  it('非好友 Bot 双 Tab：默认停会话资源，目录树内容不露出', () => {
    render(<BotSessionFilesPanel {...baseProps} botResources={botResources} botResourceTabEnabled />);
    const tablist = screen.getByRole('tablist', { name: '资源来源' });
    expect(tablist).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '会话资源' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: 'Bot 资源目录' })).toHaveAttribute('aria-selected', 'false');
    expect(screen.getAllByText('手法还原结果.json').length).toBeGreaterThanOrEqual(1);
    expect(screen.queryAllByText('AGENTS.md').length).toBe(0);
  });

  it('下钻预览视图隐藏来源 Tab，返回文件列表再露出（2026-12-04 验收拍板）', () => {
    render(<BotSessionFilesPanel {...baseProps} botResources={botResources} botResourceTabEnabled />);
    // 列表层：Tab 露出
    expect(screen.getByRole('tablist', { name: '资源来源' })).toBeInTheDocument();
    // 下钻预览：返回导航已在预览头部，Tab 不渲染
    fireEvent.click(screen.getAllByText('手法还原结果.json')[0]);
    expect(screen.queryByRole('tablist', { name: '资源来源' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '返回文件列表' })).toBeInTheDocument();
    // 返回文件列表：Tab 再露出
    fireEvent.click(screen.getByRole('button', { name: '返回文件列表' }));
    expect(screen.getByRole('tablist', { name: '资源来源' })).toBeInTheDocument();
  });

  it('目录 Tab 文件行「引用」按钮透传 onReferenceResource；缺省不渲染该按钮', () => {
    const { rerender } = render(
      <BotSessionFilesPanel {...baseProps} botResources={botResources} botResourceTabEnabled />,
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Bot 资源目录' }));
    // 未注入回调：无引用按钮（复制路径兜底仍在）
    expect(screen.queryByRole('button', { name: '引用AGENTS.md' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '复制路径AGENTS.md' })).toBeInTheDocument();

    const onReferenceResource = jest.fn();
    rerender(
      <BotSessionFilesPanel
        {...baseProps}
        botResources={botResources}
        botResourceTabEnabled
        onReferenceResource={onReferenceResource}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: '引用AGENTS.md' }));
    expect(onReferenceResource).toHaveBeenCalledWith('AGENTS.md');
  });

  it('目录文件下钻预览（2026-12-04 验收）：同款 PreviewPane、Tab 隐藏、头部引用/下载、返回回目录树', async () => {
    const onReferenceResource = jest.fn();
    render(
      <BotSessionFilesPanel
        {...baseProps}
        botResources={botResources}
        botResourceTabEnabled
        onReferenceResource={onReferenceResource}
      />,
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Bot 资源目录' }));
    // 下钻：点击文本文件行本体（预览门禁内，md 属文本可预览）
    fireEvent.click(screen.getByRole('button', { name: '预览AGENTS.md' }));
    expect(screen.getByTestId('directory-files-preview')).toBeInTheDocument();
    // 来源 Tab 与「会话资源」下钻同口径隐藏
    expect(screen.queryByRole('tablist', { name: '资源来源' })).not.toBeInTheDocument();
    // 头部操作：返回导航 + 引用（透传工作区路径）+ 下载
    expect(screen.getByRole('button', { name: '返回文件列表' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '引用' }));
    expect(onReferenceResource).toHaveBeenCalledWith('AGENTS.md');
    // 预览就绪：文本类型 Badge 露出（preview mock 返回文本内容，富渲染由共享 PreviewBody 承担）
    expect(await screen.findByText('文本')).toBeInTheDocument();
    // 返回目录树：下钻视图退出、来源 Tab 再露出
    fireEvent.click(screen.getByRole('button', { name: '返回文件列表' }));
    expect(screen.queryByTestId('directory-files-preview')).not.toBeInTheDocument();
    expect(screen.getByRole('tablist', { name: '资源来源' })).toBeInTheDocument();
  });

  it('切换到「Bot 资源目录」→ 只读树接管主体，会话列表隐藏', () => {
    render(<BotSessionFilesPanel {...baseProps} botResources={botResources} botResourceTabEnabled />);
    fireEvent.click(screen.getByRole('tab', { name: 'Bot 资源目录' }));
    expect(screen.getByRole('tab', { name: 'Bot 资源目录' })).toHaveAttribute('aria-selected', 'true');
    // 行内名称与 sr-only 全路径两处文本命中（root 级文件 path===name）
    expect(screen.getAllByText('AGENTS.md').length).toBeGreaterThanOrEqual(1);
    // 会话资源列表与上传入口隐藏（目录 Tab 为只读躯壳）
    expect(screen.queryAllByText('手法还原结果.json').length).toBe(0);
    expect(screen.queryByRole('button', { name: '上传文件' })).not.toBeInTheDocument();
  });

  it('首拉 404 收起（tabEnabled 翻 false）自动退回会话资源且 Tab 栏消失', () => {
    const { rerender } = render(
      <BotSessionFilesPanel {...baseProps} botResources={botResources} botResourceTabEnabled />,
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Bot 资源目录' }));
    expect(screen.getAllByText('AGENTS.md').length).toBeGreaterThanOrEqual(1);

    rerender(<BotSessionFilesPanel {...baseProps} botResources={botResources} />);
    expect(screen.queryByRole('tablist', { name: '资源来源' })).not.toBeInTheDocument();
    expect(screen.getAllByText('手法还原结果.json').length).toBeGreaterThanOrEqual(1);
    expect(screen.queryAllByText('AGENTS.md').length).toBe(0);
  });
});
