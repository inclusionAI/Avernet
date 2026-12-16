/** @jest-environment jsdom */
/**
 * PublishExcludeModal 关键路径测试
 *  - 打开即 load（entity_id 契约注入）；查询失败横幅 + 重试接线
 *  - 树渲染：系统目录禁选 + pill；已落库行「已排除」pill；草稿行高亮；统计文件数按钮
 *  - 保存流：脏判定（无差禁用 / 有差可存）；成功 toast + onRulesSaved + 关闭；
 *    失败「保存中断」（含失败路径）且弹窗保留
 *  - 额外路径区：树外深层路径 X 移除 → 「将取消排除」+ Undo 恢复
 * Hook 全部 jest-mock 且模块级稳定引用（jsdom OOM 红线）。
 */
import { PublishExcludeModal } from '@/components/BotWorkshop/BotCard/PublishExcludeModal';
import type { BotEditorResource } from '@/domain/botEditor';
import type { DirectoryCountState } from '@/hooks/useDirectoryFileCounts';
import type { BuildIgnoreSnapshot } from '@/services/botWorkshop/publishExcludeService';
import '@testing-library/jest-dom';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { toast } from 'sonner';

// Radix Modal 在 jsdom 中 mock 成透传容器
jest.mock('@/components/ui/Modal', () => {
  const react = require('react');
  return {
    Modal: ({ children }: { children?: unknown }) => react.createElement('div', null, children),
    ModalContent: ({ children }: { children?: unknown }) =>
      react.createElement('div', { 'data-testid': 'modal-content' }, children),
  };
});

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

// ---------- Hook 替身（模块级稳定引用；测试按需改字段后 rerender） ----------

const mockRules = {
  snapshot: null as BuildIgnoreSnapshot | null,
  isLoading: false,
  isUpdating: false,
  error: null as string | null,
  load: jest.fn().mockResolvedValue(true),
  save: jest.fn(),
  reset: jest.fn(),
};

const mockCounts = {
  counts: {} as Record<string, DirectoryCountState>,
  ensureCount: jest.fn(),
  reset: jest.fn(),
};

const mockTree = {
  visibleTree: [] as Array<{ item: BotEditorResource; depth: number }>,
  loading: false,
  error: undefined as string | undefined,
  expandedRuleKeys: [] as string[],
  pendingRuleDirs: new Set<string>(),
  draftPaths: new Set<string>(),
  savedPaths: new Set<string>(),
  applySnapshot: jest.fn(),
  removeFromDraft: jest.fn(),
  restoreToDraft: jest.fn(),
  expand: jest.fn().mockResolvedValue(undefined),
  collapse: jest.fn(),
  toggle: jest.fn(),
  checkState: (path: string) =>
    (mockTree.draftPaths.has(path) ? 'checked' : 'unchecked') as 'checked' | 'unchecked',
  isProtected: (path: string) => path === 'workspace/config',
  isDefaultExcluded: (path: string) => mockRules.snapshot?.defaultExcludes?.includes(path) ?? false,
};

jest.mock('@/hooks/usePublishIgnoreRules', () => ({
  usePublishIgnoreRules: () => mockRules,
}));
jest.mock('@/hooks/usePublishExcludeTree', () => ({
  usePublishExcludeTree: () => mockTree,
}));
jest.mock('@/hooks/useDirectoryFileCounts', () => ({
  useDirectoryFileCounts: () => mockCounts,
}));

const BOT = {
  id: 'bot-1',
  name: '测试 Bot',
  ownerId: 'owner-1',
  entityId: 'entity-1',
  runtime: { engine: 'openclaw' },
} as unknown as Parameters<typeof PublishExcludeModal>[0]['bot'];

const row = (path: string, name: string, type: 'file' | 'folder', size?: number, depth = 0) => ({
  item: { path, parentPath: '', name, type, size },
  depth,
});

const TREE_ROWS = [
  row('workspace/config', 'config', 'folder'),
  row('workspace/logs', 'logs', 'folder'),
  row('workspace/AGENTS.md', 'AGENTS.md', 'file', 1024),
];

function setup() {
  const onRulesSaved = jest.fn();
  const onClose = jest.fn();
  const utils = render(<PublishExcludeModal open bot={BOT} onRulesSaved={onRulesSaved} onClose={onClose} />);
  return { ...utils, onRulesSaved, onClose };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockRules.snapshot = null;
  mockRules.isLoading = false;
  mockRules.isUpdating = false;
  mockRules.error = null;
  mockRules.load.mockResolvedValue(true);
  mockRules.save.mockReset();
  mockTree.visibleTree = TREE_ROWS;
  mockTree.loading = false;
  mockTree.error = undefined;
  mockTree.draftPaths = new Set();
  mockTree.savedPaths = new Set();
  mockCounts.counts = {};
});

afterEach(cleanup);

describe('PublishExcludeModal — 打开与加载', () => {
  it('打开即按契约注入 botId + entityId 拉规则首包', async () => {
    setup();
    await act(async () => {});
    expect(mockRules.load).toHaveBeenCalledWith(BOT.id, BOT.entityId);
  });

  it('查询失败展示错误横幅，重试按钮重新拉取', async () => {
    mockRules.error = '无权限访问该 Bot';
    const { rerender } = setup();
    rerender(<PublishExcludeModal open bot={BOT} onRulesSaved={jest.fn()} onClose={jest.fn()} />);
    expect(screen.getByText(/查询排除规则失败：无权限访问该 Bot/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('重试'));
    expect(mockRules.load).toHaveBeenCalledWith(BOT.id, BOT.entityId);
  });

  it('服务端快照落地时同步给树（applySnapshot 播种 saved/draft）', () => {
    const { rerender } = setup();
    mockRules.snapshot = { paths: ['workspace/logs'], revision: 3 };
    rerender(<PublishExcludeModal open bot={BOT} onRulesSaved={jest.fn()} onClose={jest.fn()} />);
    expect(mockTree.applySnapshot).toHaveBeenCalledWith(['workspace/logs']);
  });

  it('关闭时作废在途请求并清空 rules / counts 本地态', () => {
    const { rerender } = setup();
    rerender(<PublishExcludeModal open={false} bot={BOT} onRulesSaved={jest.fn()} onClose={jest.fn()} />);
    expect(mockRules.reset).toHaveBeenCalled();
    expect(mockCounts.reset).toHaveBeenCalled();
  });
});

describe('PublishExcludeModal — 树渲染与交互', () => {
  it('系统目录行：复选禁用 +「系统目录」pill，不展示统计按钮', () => {
    const { container } = setup();
    const configRow = container.querySelector<HTMLElement>('li[role="treeitem"]');
    expect(configRow).not.toBeNull();
    const rowScope = within(configRow!);
    expect(rowScope.getByText('系统目录')).toBeInTheDocument();
    const checkbox = configRow!.querySelector('input[type="checkbox"]') as HTMLInputElement;
    expect(checkbox).toBeDisabled();
    expect(rowScope.queryByText('统计文件数')).not.toBeInTheDocument();
  });

  it('普通目录行展示「统计文件数」按钮，点击经 ensureCount 发起（含 ownerId 寻址）', () => {
    setup();
    // 用内联查找定位 logs 行（第二行）
    const logRow = screen.getByText('logs').closest('li')!;
    fireEvent.click(within(logRow).getByText('统计文件数'));
    expect(mockCounts.ensureCount).toHaveBeenCalledWith(BOT.id, BOT.ownerId, 'workspace/logs');
  });

  it('已落库行展示「已排除」pill；统计完成后行内直接显示数量', () => {
    mockCounts.counts = {
      'workspace/logs': { status: 'counts', instances: [{ count: 12, partial: false }], requestId: 'r' },
    } as Record<string, DirectoryCountState>;
    mockTree.savedPaths = new Set(['workspace/logs']);
    setup();
    expect(screen.getByText('已排除')).toBeInTheDocument();
    expect(screen.getByText('12 个文件')).toBeInTheDocument();
  });

  it('部分结果（扫描预算耗尽）显示 N+ 口径；失败行显示「未知」可重试', () => {
    mockCounts.counts = {
      'workspace/logs': { status: 'counts', instances: [{ count: 300, partial: true }], requestId: 'r' },
    } as Record<string, DirectoryCountState>;
    setup();
    expect(screen.getByText(/已统计 300\+ 个文件/)).toBeInTheDocument();

    mockCounts.counts = {
      'workspace/logs': { status: 'failed', errorText: '统计失败' },
    } as Record<string, DirectoryCountState>;
    cleanup();
    setup();
    const logRow = screen.getByText('logs').closest('li')!;
    fireEvent.click(within(logRow).getByText('未知'));
    expect(mockCounts.ensureCount).toHaveBeenCalledWith(BOT.id, BOT.ownerId, 'workspace/logs');
  });

  it('勾选行调用树 toggle；草稿行 amber 高亮', () => {
    setup();
    const logRow = screen.getByText('logs').closest('li')!;
    const checkbox = logRow.querySelector('input[type="checkbox"]') as HTMLInputElement;
    fireEvent.click(checkbox);
    expect(mockTree.toggle).toHaveBeenCalledWith('workspace/logs', 'folder');

    mockTree.draftPaths = new Set(['workspace/logs']);
    cleanup();
    const { container } = setup();
    expect(container.querySelector('.bg-amber-50')).not.toBeNull();
  });

  it('保存链 in-flight（isUpdating）时复选全部禁用', () => {
    mockRules.isUpdating = true;
    setup();
    const checkbox = screen
      .getByText('logs')
      .closest('li')!
      .querySelector('input[type="checkbox"]') as HTMLInputElement;
    expect(checkbox).toBeDisabled();
  });
});

describe('PublishExcludeModal — 额外排除路径区', () => {
  it('树外已保存深层路径出现在底部街区，X 移除走 removeFromDraft；Undo 恢复走 restoreToDraft', () => {
    mockTree.savedPaths = new Set(['workspace/deep/hidden']);
    mockTree.draftPaths = new Set(['workspace/deep/hidden']);
    mockRules.snapshot = { paths: ['workspace/deep/hidden'], revision: 1 };
    const { rerender } = setup();
    const extraRow = screen.getByText('workspace/deep/hidden').closest('li')!;
    expect(within(extraRow).getByText('已排除')).toBeInTheDocument();
    fireEvent.click(within(extraRow).getByLabelText('取消排除'));
    expect(mockTree.removeFromDraft).toHaveBeenCalledWith('workspace/deep/hidden');

    // 已保存但草稿已移除 →「将取消排除」+ Undo 撤销
    mockTree.draftPaths = new Set();
    rerender(<PublishExcludeModal open bot={BOT} onRulesSaved={jest.fn()} onClose={jest.fn()} />);
    const pendingRow = screen.getByText('workspace/deep/hidden').closest('li')!;
    expect(within(pendingRow).getByText('将取消排除')).toBeInTheDocument();
    fireEvent.click(within(pendingRow).getByLabelText('恢复勾选'));
    expect(mockTree.restoreToDraft).toHaveBeenCalledWith('workspace/deep/hidden');
  });
});

describe('PublishExcludeModal — 保存流', () => {
  it('无差分时保存按钮禁用；有差分可存', () => {
    mockRules.snapshot = { paths: ['workspace/logs'], revision: 1 };
    mockTree.draftPaths = new Set(['workspace/logs']);
    const { rerender } = setup();
    expect(screen.getByText('保存').closest('button')).toBeDisabled();

    mockTree.draftPaths = new Set(['workspace/logs', 'workspace/x']);
    rerender(<PublishExcludeModal open bot={BOT} onRulesSaved={jest.fn()} onClose={jest.fn()} />);
    expect(screen.getByText('保存').closest('button')).not.toBeDisabled();
  });

  it('保存成功：toast + onRulesSaved + 关闭，target 携带草稿', async () => {
    mockRules.snapshot = { paths: [], revision: 0 };
    mockTree.draftPaths = new Set(['workspace/logs', 'workspace/x']);
    mockRules.save.mockResolvedValue({ ok: true, snapshot: { paths: ['workspace/logs', 'workspace/x'], revision: 2 } });
    const { onClose, onRulesSaved } = setup();
    fireEvent.click(screen.getByText('保存'));
    await act(async () => {});
    expect(mockRules.save).toHaveBeenCalledWith(
      expect.objectContaining({ botId: BOT.id, entityId: BOT.entityId, target: ['workspace/logs', 'workspace/x'] }),
    );
    expect(toast.success).toHaveBeenCalledWith('已保存发布文件排除规则');
    expect(onRulesSaved).toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it('保存中断：toast.error 携带失败路径且弹窗保留（草稿不丢）', async () => {
    mockRules.snapshot = { paths: [], revision: 0 };
    mockTree.draftPaths = new Set(['workspace/logs']);
    mockRules.save.mockResolvedValue({
      ok: false,
      failedRuleKey: 'workspace/logs',
      errorText: 'concurrent_update：配置已被其他会话更新',
    });
    const { onClose } = setup();
    fireEvent.click(screen.getByText('保存'));
    await act(async () => {});
    expect(toast.error).toHaveBeenCalledWith(
      '保存中断：concurrent_update：配置已被其他会话更新',
      expect.objectContaining({ description: '失败路径：workspace/logs' }),
    );
    expect(onClose).not.toHaveBeenCalled();
  });

  it('GET 首包在途（isLoading）时保存按钮禁用，防未播种误算差分', () => {
    mockRules.isLoading = true;
    mockTree.draftPaths = new Set(['workspace/logs']);
    setup();
    expect(screen.getByText('保存').closest('button')).toBeDisabled();
  });
});


it('后端默认排除固定勾选且不进入保存草稿', () => {
  mockRules.snapshot = { paths: [], revision: 0, defaultExcludes: ['workspace/logs'] };
  const { container } = setup();
  const target = [...container.querySelectorAll('li[role="treeitem"]')].find((item) => item.textContent?.includes('logs'))!;
  expect(within(target as HTMLElement).getByText('默认排除')).toBeInTheDocument();
  expect(within(target as HTMLElement).getByRole('checkbox')).toBeChecked();
  expect(within(target as HTMLElement).getByRole('checkbox')).toBeDisabled();
  expect(mockTree.draftPaths.has('workspace/logs')).toBe(false);
});
