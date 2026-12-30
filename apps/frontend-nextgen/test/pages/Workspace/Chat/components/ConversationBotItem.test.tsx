/** @jest-environment jsdom */
// Bot 行折叠契约：左侧箭头随主 Bot 按钮展开/收起，右侧仅保留会话与管理操作。
import { ConversationBotItem } from '@/pages/Workspace/Chat/components/ConversationBotItem';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { firstPageOf } from '@/pages/Workspace/Chat/hooks/conversationSessionCache';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactElement } from 'react';

const bot: ChatBotView = {
  botId: 'bot-1',
  realBotId: 'bot-1',
  displayName: '测试 Bot',
  online: true,
  chatable: true,
};

const noop = () => undefined;

function renderBotItem(
  overrides: {
    expanded?: boolean;
    expandedElsewhere?: boolean;
    section?: 'friend' | 'managed' | 'team';
    onToggle?: () => void;
    bot?: Partial<ChatBotView>;
    botSelected?: boolean;
    createSessionPending?: boolean;
    onOpenBotManagement?: (bot: ChatBotView) => void;
    onRemoveFriend?: (bot: ChatBotView) => void;
  } = {},
) {
  const onToggle = overrides.onToggle ?? jest.fn();
  const utils = render(
    <ConversationBotItem
      bot={{ ...bot, ...overrides.bot }}
      section={overrides.section ?? 'managed'}
      expanded={overrides.expanded ?? false}
      expandedElsewhere={overrides.expandedElsewhere ?? false}
      selectedSessionId={null}
      botSelected={overrides.botSelected ?? false}
      origin="mine"
      scope="all"
      sessionKey=""
      sessions={undefined}
      onToggle={onToggle}
      onOriginChange={noop}
      onScopeChange={noop}
      onSearchSession={noop}
      onCreateSession={noop}
      onSelectSession={noop}
      createSessionPending={overrides.createSessionPending}
      onLoadMore={noop}
      onToggleFavorite={noop}
      isFavoritePending={() => false}
      onOpenBotManagement={overrides.onOpenBotManagement}
      onRemoveFriend={overrides.onRemoveFriend}
    />,
  );
  return { ...utils, onToggle };
}

function rerenderBotItem(
  rerender: (ui: ReactElement) => void,
  overrides: { expanded?: boolean; botSelected?: boolean } = {},
) {
  rerender(
    <ConversationBotItem
      bot={bot}
      section="managed"
      expanded={overrides.expanded ?? false}
      selectedSessionId={null}
      botSelected={overrides.botSelected ?? false}
      origin="mine"
      scope="all"
      sessionKey=""
      sessions={undefined}
      onToggle={noop}
      onOriginChange={noop}
      onScopeChange={noop}
      onSearchSession={noop}
      onCreateSession={noop}
      onSelectSession={noop}
      onLoadMore={noop}
      onToggleFavorite={noop}
      isFavoritePending={() => false}
    />,
  );
}

describe('ConversationBotItem 归属增强（2026-10-22 体验精修二轮）', () => {
  it('收起态箭头向右，展开入口由主 Bot 按钮承载', () => {
    renderBotItem({ expanded: false });
    const button = screen.getByRole('button', { name: '测试 Bot' });
    expect(button).toHaveAttribute('aria-expanded', 'false');
    const arrow = button.querySelector('svg.lucide-chevron-right');
    expect(arrow).toBeInTheDocument();
    expect(arrow).not.toHaveClass('rotate-90');
  });

  it('展开区带 conversation-area-in 进入动效类(reduced-motion 由 global.css 静止)', () => {
    const { container } = renderBotItem({ expanded: true });
    const area = container.querySelector('div[aria-label^="会话列表："]');
    expect(area).toHaveClass('conversation-area-in');
  });
});

describe('ConversationBotItem 紧凑单行几何（#2990 形态回退, 2026-10-26）', () => {
  it('行高回落 40px、头像 24px,名称与引擎徽章同容器水平排布', () => {
    const { container } = renderBotItem({ bot: { engine: 'openclaw' } });
    // 行容器 40px 单行,主按钮同步(min-h-10 + py-0.5)。
    const button = screen.getByRole('button', { name: '测试 Bot' });
    expect(button.parentElement).toHaveClass('min-h-10');
    expect(button).toHaveClass('min-h-10', 'py-0.5');
    // 左侧 44px 槽容纳 12px 箭头、8px 间距与 24px 头像，名称位置保持不变。
    expect(button.parentElement).toHaveClass('pl-0', 'pr-2');
    const slot = container.querySelector('span.h-9.w-11') as HTMLElement;
    expect(slot.firstElementChild).toHaveClass('lucide-chevron-right', 'h-3', 'w-3');
    expect(slot.lastElementChild).toHaveClass('h-6', 'w-6');
    // 文字容器水平排布:名称与徽章同行(flex-col 移除)。
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    const column = title.parentElement as HTMLElement;
    expect(column).toHaveClass('items-center', 'gap-1');
    // 操作按钮让位后的“剩余内容盒”才是响应基准,避免窄侧栏 hover 时名称为 0。
    expect(column).toHaveClass('@container/conversation-bot-title');
    // 名称保留最小可视宽但不用 flex-1 吃满整行:tag 紧跟名称之后,不被固定推到行尾。
    expect(title).toHaveClass('min-w-12');
    expect(title).not.toHaveClass('flex-1');
    expect(column).not.toHaveClass('flex-col');
    // 名称不再独占整行(w-full 移除),与徽章互为兄弟共享一行。
    expect(title).not.toHaveClass('w-full');
    expect(title.nextElementSibling).toBeTruthy();
  });
});

describe('ConversationBotItem 操作区', () => {
  it('遮盖底撤除:操作区不再叠 sidebar-actions-cover 底色,按钮间保持等宽 2px 间隙', () => {
    renderBotItem();
    const cover = screen.getByRole('button', { name: '新建会话' }).parentElement as HTMLElement;
    expect(cover).toBeTruthy();
    // 不再叠与行底不一致的操作区底色。
    expect(cover.className).not.toContain('sidebar-actions-cover-hover');
    expect(cover.className).not.toContain('sidebar-actions-cover-selected');
    // 间隙节奏统一:按钮间 gap-0.5(2px);#2990 紧凑单行后行尾无箭头位,操作区贴行右缘(right-2)。
    expect(cover.className).toContain('gap-0.5');
    expect(cover.className).toContain('right-2');
    // 渐隐区紧凑化(2026-11-03):20px→10px,让位预算同步收紧。
    expect(cover).toHaveClass('pl-2.5');
    expect(cover.className).toContain('mask-[linear-gradient(to_right,transparent,black_10px)]');
  });

  it('展开行操作组常驻:静态让位且 icon 常显(2026-12-21 点开即操作,反转 2026-11-05 hover 收回)', () => {
    const { container } = renderBotItem({ expanded: true });
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    // 展开箭头在左侧，右侧新建/检索/筛选三个按钮预留 86px。
    const column = title?.parentElement as HTMLElement;
    expect(column).toHaveClass('pr-[86px]');
    expect(column.className).not.toContain('group-hover:pr-');
    const create = screen.getByRole('button', { name: '新建会话' });
    expect(create).toHaveClass('opacity-100');
    expect(create).not.toHaveClass('opacity-0');
    expect(create.className).toContain('group-hover:opacity-100');
    expect(create.className).toContain('group-focus-within:opacity-100');
    expect(create.className).toContain('group-has-[[data-state=open]]:opacity-100');
    expect(create.className).toContain('[@media(hover:none)]:opacity-100');
  });

  it('展开且有「Bot 管理」入口时静态让位 4 按钮 112px（紧凑几何,2026-12-21 展开即钉住）', () => {
    const { container } = renderBotItem({
      expanded: true,
      bot: { spaceId: '101' },
      onOpenBotManagement: noop,
    });
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    // 展开钉住:右侧 4 按钮静态让位 112px,非 hover 态保留。
    expect((title?.parentElement as HTMLElement).className).toContain('pr-[112px]');
    // 未展开未选中(非钉住态)走临时让位变体,筛选菜单打开期间(data-state=open)同样让位,
    // 鼠标移出行、菜单仍开时不塌缩。
    const { container: collapsed } = renderBotItem({
      bot: { spaceId: '101' },
      onOpenBotManagement: noop,
    });
    const collapsedTitle = Array.from(collapsed.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    const collapsedColumn = collapsedTitle.parentElement as HTMLElement;
    expect(collapsedColumn.className).toContain('group-hover:pr-[112px]');
    expect(collapsedColumn.className).toContain('group-has-[[data-state=open]]:pr-[112px]');
  });

  it('当前舞台所属 Bot 名称点亮 #09090B(行锚点,与会话胶囊两级选中;2026-11-02 回归中性深)', () => {
    const { container, rerender } = renderBotItem({ botSelected: true });
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    expect(title).toHaveClass('text-foreground');
    // 名称规格与会话标题一致(2026-10-22 需求):13px 常规字重,目录不再加粗强调。
    expect(title).toHaveClass('text-[13px]', 'font-normal');
    // 非舞台 Bot 保持常规灰名。
    rerenderBotItem(rerender, { botSelected: false });
    const plainTitle = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    expect(plainTitle).not.toHaveClass('text-foreground');
  });
});

describe('ConversationBotItem 操作组常驻(2026-12-21 反转 #3614:选中+展开行钉住)', () => {
  it('选中行操作 icon 常显(不依赖 hover),名称行走同宽静态让位', () => {
    const { container } = renderBotItem({ botSelected: true, expanded: true });
    // 新建/检索/筛选常显，展开箭头已迁移至左侧。
    const create = screen.getByRole('button', { name: '新建会话' });
    expect(create.className).toContain('opacity-100');
    expect(create.className).not.toContain('opacity-0');
    // 静态让位与 hover 同宽，三个操作按钮预留 86px。
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    const column = title?.parentElement as HTMLElement;
    expect(column).toHaveClass('pr-[86px]');
    expect(column.className).not.toContain('group-hover:pr-');
  });

  it('展开未选中行同样钉住(2026-12-21 点开即操作:hover 离开不收操作组)', () => {
    const { container } = renderBotItem({ expanded: true });
    const create = screen.getByRole('button', { name: '新建会话' });
    expect(create).toHaveClass('opacity-100');
    expect(create).not.toHaveClass('opacity-0');
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    const column = title?.parentElement as HTMLElement;
    expect(column).toHaveClass('pr-[86px]');
    expect(column.className).not.toContain('group-hover:pr-');
  });

  it('存在其他展开行时选中行让位(单钉互斥,产品拍板):回退 hover 显隐、徽章恢复显示', () => {
    const { container } = renderBotItem({
      botSelected: true,
      expandedElsewhere: true,
      bot: { engine: 'openclaw' },
    });
    const create = screen.getByRole('button', { name: '新建会话' });
    expect(create).toHaveClass('opacity-0');
    expect(create).not.toHaveClass('opacity-100');
    expect(create.className).toContain('group-hover:opacity-100');
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    const column = title?.parentElement as HTMLElement;
    expect(column.className).toContain('group-hover:pr-');
    const badge = Array.from(container.querySelectorAll('span')).find((el) =>
      el.textContent === 'OpenClaw',
    ) as HTMLElement;
    expect(badge).not.toHaveClass('hidden');
    expect(badge.className).toContain('group-hover:hidden');
  });

  it('未展开未选中行维持 hover 显隐(回归锚定:钉住只覆盖选中+展开)', () => {
    renderBotItem();
    const create = screen.getByRole('button', { name: '新建会话' });
    expect(create).toHaveClass('opacity-0');
    expect(create).not.toHaveClass('opacity-100');
    expect(create.className).toContain('group-hover:opacity-100');
  });

  it('钉住行徽章恒让位隐藏(拍板:与不可用行同款,单钉互斥下同一时刻至多一行承担)', () => {
    const { container } = renderBotItem({ botSelected: true, bot: { engine: 'openclaw' } });
    const badge = Array.from(container.querySelectorAll('span')).find((el) =>
      el.textContent === 'OpenClaw',
    ) as HTMLElement;
    expect(badge).toHaveClass('hidden');
  });

  it('不可用行不参与钉住:让位与常驻链路维持 #3614 语义', () => {
    const { container } = renderBotItem({
      botSelected: true,
      expanded: true,
      bot: { status: 'FAILED', spaceId: '101' },
      onOpenBotManagement: noop,
    });
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    // 不可用行走既有单按钮几何(pr-9),选中+展开均不套用静态让位。
    expect(title.parentElement).toHaveClass('pr-9');
    // 「Bot 管理」常驻来自不可用运维直达,与钉住无关。
    expect(screen.getByRole('button', { name: '跳转至 Bot 管理' })).toHaveClass('opacity-100');
  });
});

describe('ConversationBotItem 左侧展开箭头', () => {
  it.each([false, true])('箭头始终位于头像前并触发行切换（expanded=%s）', (expanded) => {
    const { onToggle } = renderBotItem({ expanded });
    const row = screen.getByRole('button', { name: '测试 Bot' });
    const arrow = row.querySelector('svg.lucide-chevron-right')!;
    expect(row).toHaveAttribute('aria-expanded', String(expanded));
    expect(arrow.parentElement?.firstElementChild).toBe(arrow);
    expect(arrow.nextElementSibling).toHaveClass('h-6', 'w-6');
    expect(arrow.classList.contains('rotate-90')).toBe(expanded);
    expect(screen.queryByRole('button', { name: '收起会话列表' })).not.toBeInTheDocument();
    fireEvent.click(arrow);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it('主 Bot 按钮保留键盘/读屏展开状态及切换入口', () => {
    const { onToggle } = renderBotItem({ expanded: true });
    const row = screen.getByRole('button', { name: '测试 Bot' });
    expect(row).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(row);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it('不可chatable的 Bot 不显示展开箭头', () => {
    const { container } = render(
      <ConversationBotItem
        bot={{ ...bot, chatable: false }}
        section="managed"
        expanded={true}
        selectedSessionId={null}
        origin="mine"
        scope="all"
        sessionKey=""
        onToggle={noop}
        onOriginChange={noop}
        onScopeChange={noop}
        onSearchSession={noop}
        onCreateSession={noop}
        onSelectSession={noop}
        onLoadMore={noop}
        onToggleFavorite={noop}
        isFavoritePending={() => false}
        />,
    );
    // 整行只剩主按钮，无会话操作组。
    expect(container.querySelectorAll('button').length).toBe(1);
    expect(container.querySelector('svg.lucide-chevron-right')).toHaveClass('invisible');
  });
});

describe('ConversationBotItem AgentCoding 会话操作', () => {
  it.each([
    ['mine', 'mine-session', false],
    ['others', 'bcs-cli:other-session', true],
    ['collab', 'collab-session:agent:member-task', true],
  ] as const)('AgentCoding %s 列表同时提供更多操作和收藏入口', (origin, sessionId, flatSharedSessions) => {
    render(
      <ConversationBotItem
        bot={{ ...bot, isAgentCodingBot: true }}
        section="managed"
        expanded
        selectedSessionId={null}
        botSelected={false}
        origin={origin}
        scope="all"
        sessionKey=""
        sessions={firstPageOf(
          [
            {
              sessionId,
              botId: bot.botId,
              title: 'Coding 会话',
              messageCount: 1,
              gmtCreate: '',
              gmtModified: '',
              favorite: true,
            },
          ],
          1,
        )}
        flatCodingSharedSessions={flatSharedSessions}
        onToggle={noop}
        onOriginChange={noop}
        onScopeChange={noop}
        onSearchSession={noop}
        onCreateSession={noop}
        onSelectSession={noop}
        onLoadMore={noop}
        onToggleFavorite={noop}
        isFavoritePending={() => false}
        sessionActions={{ run: jest.fn().mockResolvedValue(true), pending: false }}
      />,
    );

    expect(screen.getByRole('button', { name: '会话更多操作' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '取消收藏' })).toBeInTheDocument();
    expect(screen.queryByText('只读')).not.toBeInTheDocument();
  });

  it('普通 Bot 他人发起列表仍拒绝三点操作和收藏', () => {
    render(
      <ConversationBotItem
        bot={{ ...bot }}
        section="managed"
        expanded
        selectedSessionId={null}
        botSelected={false}
        origin="others"
        scope="all"
        sessionKey=""
        sessions={firstPageOf(
          [
            {
              sessionId: 'bcs-cli:other-session',
              botId: bot.botId,
              title: '普通 Bot 会话',
              messageCount: 1,
              gmtCreate: '',
              gmtModified: '',
              favorite: true,
            },
          ],
          1,
        )}
        flatCodingSharedSessions
        onToggle={noop}
        onOriginChange={noop}
        onScopeChange={noop}
        onSearchSession={noop}
        onCreateSession={noop}
        onSelectSession={noop}
        onLoadMore={noop}
        onToggleFavorite={noop}
        isFavoritePending={() => false}
        sessionActions={{ run: jest.fn().mockResolvedValue(true), pending: false }}
      />,
    );
    expect(screen.queryByRole('button', { name: '会话更多操作' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '取消收藏' })).not.toBeInTheDocument();
    expect(screen.getByText('只读')).toBeInTheDocument();
  });
});

describe('ConversationBotItem 新建会话 pending', () => {
  it('新建会话在途时按钮禁用并切换为 loading 图标', () => {
    renderBotItem({ bot: { isAgentCodingBot: true }, createSessionPending: true });
    const createButton = screen.getByRole('button', { name: '新建会话' });
    expect(createButton).toBeDisabled();
    expect(createButton.querySelector('.animate-spin')).not.toBeNull();
  });
});

describe('ConversationBotItem Coding Bot', () => {
  it.each([['managed'], ['team'], ['friend']] as const)(
    '%s 分组 chatable Coding Bot 走普通会话交互，不再外跳',
    (section) => {
      const onToggle = jest.fn();
      const { container, getByRole } = render(
        <ConversationBotItem
          bot={{
            ...bot,
            isAgentCodingBot: true,
            templateName: 'Coding Bot',
            chatable: true,
          }}
          section={section}
          expanded={false}
          selectedSessionId={null}
          botSelected={false}
          origin="mine"
          scope="all"
          sessionKey=""
          sessions={undefined}
          onToggle={onToggle}
          onOriginChange={noop}
          onScopeChange={noop}
          onSearchSession={noop}
          onCreateSession={jest.fn()}
          onSelectSession={noop}
          onLoadMore={noop}
          onToggleFavorite={noop}
          isFavoritePending={() => false}
        />,
      );

      expect(container.querySelector('span[role="presentation"]')).toBeNull();
      expect(getByRole('button', { name: '新建会话' })).toBeInTheDocument();
      expect(getByRole('button', { name: '会话ID检索' })).toBeInTheDocument();
      fireEvent.click(getByRole('button', { name: '测试 Bot' }));
      expect(onToggle).toHaveBeenCalledTimes(1);
    },
  );
});

describe('ConversationBotItem 会话ID检索入口', () => {
  const renderRow = (over: {
    scope?: 'all' | 'favorite';
    origin?: 'mine' | 'others';
    sessionKey?: string;
    expanded?: boolean;
    chatable?: boolean;
    isAgentCodingBot?: boolean;
    onSearchSession?: (sessionKey: string) => void;
  } = {}) => {
    const onSearchSession = over.onSearchSession ?? jest.fn();
    const utils = render(
      <ConversationBotItem
        bot={{
          ...bot,
          chatable: over.chatable ?? true,
          isAgentCodingBot: over.isAgentCodingBot,
        }}
        section="managed"
        expanded={over.expanded ?? false}
        selectedSessionId={null}
        origin={over.origin ?? 'mine'}
        scope={over.scope ?? 'all'}
        sessionKey={over.sessionKey ?? ''}
        onToggle={noop}
        onOriginChange={noop}
        onScopeChange={noop}
        onSearchSession={onSearchSession}
        onCreateSession={noop}
        onSelectSession={noop}
        onLoadMore={noop}
        onToggleFavorite={noop}
        isFavoritePending={() => false}
        />,
    );
    return { ...utils, onSearchSession };
  };

  it('有效范围 all(含他人发起视角)始终提供搜索入口', () => {
    renderRow({ origin: 'mine', scope: 'all' });
    expect(screen.getByRole('button', { name: '会话ID检索' })).toBeInTheDocument();
  });

  it('仅 all 有效范围展示搜索切换到 favorite 后隐藏', () => {
    renderRow({ scope: 'favorite' });
    expect(screen.queryByRole('button', { name: '会话ID检索' })).not.toBeInTheDocument();
  });

  it('origin=others 沿用 all 有效范围,仍保留搜索入口', () => {
    renderRow({ origin: 'others' });
    expect(screen.getByRole('button', { name: '会话ID检索' })).toBeInTheDocument();
  });

  it('Coding Bot 保留搜索入口，不可聊 Bot 不渲染搜索入口', () => {
    const coding = renderRow({ isAgentCodingBot: true });
    expect(screen.getByRole('button', { name: '会话ID检索' })).toBeInTheDocument();
    coding.unmount();
    renderRow({ chatable: false });
    expect(screen.queryByRole('button', { name: '会话ID检索' })).not.toBeInTheDocument();
  });

  it('生效中的检索在收起时仍可见:🔍 常显并给行名称让位', () => {
    const { container } = renderRow({ sessionKey: 'agent:main:live', expanded: false });
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    // 生效中的检索:🔍 icon 级常显(2026-11-04 显隐重构),行名称仅按激活 icon 让位 pr-9。
    expect(title?.parentElement).toHaveClass('pr-9');
    // 🔍 按钮激活态常显 + 品牌蓝标记生效条件。
    const searchButton = screen.getByRole('button', { name: '会话ID检索' });
    expect(searchButton).toHaveClass('opacity-100');
    expect(searchButton).toHaveClass('text-primary');
  });

  it('提交检索透传 onSearchSession(已 trim),清空提交传播空串', () => {
    const { onSearchSession } = renderRow({ expanded: true });
    fireEvent.click(screen.getByRole('button', { name: '会话ID检索' }));
    const input = screen.getByRole('textbox', { name: '会话ID检索' }) as HTMLInputElement;
    fireEvent.change(input, { target: { value: ' agent:main:k1 ' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onSearchSession).toHaveBeenCalledWith('agent:main:k1');
    fireEvent.change(input, { target: { value: '' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onSearchSession).toHaveBeenCalledWith('');
  });
});

describe('ConversationBotItem Bot 可用状态(FAILED/PENDING 整行禁用)', () => {
  it('FAILED Bot:整行置灰禁用,点击不触发展开,操作区/箭头/展开区不渲染', () => {
    const { onToggle } = renderBotItem({ bot: { status: 'FAILED' }, expanded: true });
    // 行容器:置灰 + aria-disabled。
    const row = document.querySelector('div[aria-disabled="true"]') as HTMLElement;
    expect(row).toBeTruthy();
    expect(row.className).toContain('opacity-60');
    // 点击主按钮不触发展开。
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).not.toHaveBeenCalled();
    // 操作区(新建/检索/筛选)与行内角标不渲染;展开区即使 expanded 也不渲染。
    expect(screen.queryByRole('button', { name: '新建会话' })).not.toBeInTheDocument();
    expect(document.querySelector('span[role="presentation"]')).toBeNull();
    expect(screen.queryByLabelText('会话列表：测试 Bot')).not.toBeInTheDocument();
  });

  it('PENDING Bot:同样整行禁用,点击不触发展开', () => {
    const { onToggle } = renderBotItem({ bot: { status: 'PENDING' } });
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).not.toHaveBeenCalled();
    expect(document.querySelector('div[aria-disabled="true"]')).toBeTruthy();
  });

  it.each([
    ['managed', 'OFFLINE', '该 Bot 已下线，暂时无法发起会话'],
    ['managed', 'RECYCLED', '该 Bot 已回收，暂时无法发起会话'],
    ['managed', 'RELEASED', '该 Bot 已回收，暂时无法发起会话'],
    ['team', 'OFFLINE', '该 Bot 已下线，暂时无法发起会话'],
    ['team', 'RECYCLED', '该 Bot 已回收，暂时无法发起会话'],
    ['team', 'RELEASED', '该 Bot 已回收，暂时无法发起会话'],
  ] as const)('%s 分组的 %s Bot 整行置灰禁用并提示原因', async (section, status, reason) => {
    const { onToggle } = renderBotItem({ section, bot: { status }, expanded: true });
    const row = document.querySelector('div[aria-disabled="true"]') as HTMLElement;
    expect(row).toBeTruthy();
    expect(row).toHaveClass('opacity-60');
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('会话列表：测试 Bot')).not.toBeInTheDocument();
    fireEvent.pointerMove(row, { pointerType: 'mouse' });
    await waitFor(() => expect(screen.getByRole('tooltip')).toHaveTextContent(reason));
  });

  it('不可用 Bot 悬停显示原因 tooltip(FAILED 与 PENDING 文案区分)', async () => {
    const { unmount } = renderBotItem({ bot: { status: 'FAILED' } });
    const failedRow = document.querySelector('div[aria-disabled="true"]') as HTMLElement;
    fireEvent.pointerMove(failedRow, { pointerType: 'mouse' });
    fireEvent.focusIn(failedRow);
    await waitFor(() =>
      expect(
        screen.getByText('该 Bot 因创建或运行异常暂时无法使用；可在 Bot 管理中尝试运维恢复'),
      ).toBeInTheDocument(),
    );
    unmount();

    renderBotItem({ bot: { status: 'PENDING' } });
    const pendingRow = document.querySelector('div[aria-disabled="true"]') as HTMLElement;
    fireEvent.pointerMove(pendingRow, { pointerType: 'mouse' });
    fireEvent.focusIn(pendingRow);
    await waitFor(() =>
      expect(screen.getByText('该 Bot 正在创建或重启中，暂时无法使用，完成后可刷新重试')).toBeInTheDocument(),
    );
  });

  it('ACTIVE Bot 行为不变:可展开,无禁用属性', () => {
    const { onToggle } = renderBotItem({ bot: { status: 'ACTIVE' } });
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(document.querySelector('div[aria-disabled="true"]')).toBeNull();
  });

  it('缺省 status(好友关系等无状态数据源)行为不变:可展开', () => {
    const { onToggle } = renderBotItem();
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).toHaveBeenCalledTimes(1);
  });
});

describe('ConversationBotItem 「Bot 管理」前置直达（#2990 还原,2026-11-05 收拢一层）', () => {
  it('提供回调且 Bot 有 spaceId:渲染「跳转至 Bot 管理」入口', () => {
    renderBotItem({ bot: { spaceId: '101' }, onOpenBotManagement: noop });
    expect(screen.getByRole('button', { name: '跳转至 Bot 管理' })).toBeInTheDocument();
  });

  it('未传回调隐藏入口，缺空间保留入口以显示预检查说明', () => {
    const { unmount } = renderBotItem({ bot: { spaceId: '101' } });
    expect(screen.queryByRole('button', { name: '跳转至 Bot 管理' })).not.toBeInTheDocument();
    unmount();
    renderBotItem({ onOpenBotManagement: noop });
    expect(screen.getByRole('button', { name: '跳转至 Bot 管理' })).toBeInTheDocument();
  });

  it('点击「跳转至 Bot 管理」直接触发 onOpenBotManagement(bot)(前置直达,无菜单两层)', async () => {
    const onOpenBotManagement = jest.fn();
    renderBotItem({ bot: { spaceId: '101' }, onOpenBotManagement });
    fireEvent.click(screen.getByRole('button', { name: '跳转至 Bot 管理' }));
    await waitFor(() => expect(onOpenBotManagement).toHaveBeenCalledTimes(1));
    expect(onOpenBotManagement.mock.calls[0][0]).toMatchObject({ botId: 'bot-1', spaceId: '101' });
  });

  it('FAILED 行无回调不渲染「跳转至 Bot 管理」(不可用行不出现空入口)', () => {
    renderBotItem({ bot: { status: 'FAILED', spaceId: '101' } });
    expect(screen.queryByRole('button', { name: '跳转至 Bot 管理' })).not.toBeInTheDocument();
  });

  it('不可用 Bot「跳转至 Bot 管理」常驻可见(运维直达,会话类入口不渲染)', async () => {
    const onOpenBotManagement = jest.fn();
    const { container } = renderBotItem({
      bot: { status: 'FAILED', spaceId: '101' },
      onOpenBotManagement,
    });
    // 常驻可见(2026-11-04 显隐重构:常驻下移至 icon 级,容器不整体控制);不随 hover 变化。
    expect(screen.getByRole('button', { name: '跳转至 Bot 管理' })).toHaveClass('opacity-100');
    // 不可用行让位收敛到单按钮几何:10 渐隐区+Bot 管理入口+右内边距(2026-11-03 紧凑化),不从 hover 变化。
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('truncate'),
    ) as HTMLElement;
    expect(title.parentElement).toHaveClass('pr-9');
    expect(title.parentElement).not.toHaveClass('group-hover:pr-[112px]');
    // 会话类入口不渲染。
    expect(screen.queryByRole('button', { name: '新建会话' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '会话ID检索' })).not.toBeInTheDocument();
    // 前置直达:入口常驻可点,直接点击触发回调(无菜单两层)。
    fireEvent.click(screen.getByRole('button', { name: '跳转至 Bot 管理' }));
    await waitFor(() => expect(onOpenBotManagement).toHaveBeenCalledTimes(1));
  });

  it('筛选菜单打开期间操作区钉住:icon 级含 data-state=open 钉住类(静态类断言,jsdom 不算选择器)', () => {
    renderBotItem({ bot: { spaceId: '101' }, onOpenBotManagement: noop });
    // 显隐下沉 icon 级(2026-11-04):钉住类在每个按钮上,筛选菜单打开期间整组可见、鼠标移出不塌缩。
    expect(screen.getByRole('button', { name: '跳转至 Bot 管理' }).className).toContain(
      'group-has-[[data-state=open]]:opacity-100',
    );
    expect(screen.getByRole('button', { name: '新建会话' }).className).toContain(
      'group-has-[[data-state=open]]:opacity-100',
    );
  });

  it('origin=others 只读视角仍渲染「跳转至 Bot 管理」入口(管理动作不随只读隐藏)', () => {
    render(
      <ConversationBotItem
        bot={{ ...bot, spaceId: '101' }}
        section="managed"
        expanded={false}
        selectedSessionId={null}
        origin="others"
        scope="all"
        sessionKey=""
        onToggle={noop}
        onOriginChange={noop}
        onScopeChange={noop}
        onSearchSession={noop}
        onCreateSession={noop}
        onSelectSession={noop}
        onLoadMore={noop}
        onToggleFavorite={noop}
        isFavoritePending={() => false}
        onOpenBotManagement={noop}
      />,
    );
    // 只读视角新建会话不渲染;「跳转至 Bot 管理」是管理动作,owner 直达保留。
    expect(screen.queryByRole('button', { name: '新建会话' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '跳转至 Bot 管理' })).toBeInTheDocument();
  });
});

describe('ConversationBotItem 行徽标', () => {
  const renderBadgeRow = (overrides: Partial<ChatBotView> = {}) => {
    return render(
      <ConversationBotItem
        bot={{ ...bot, ...overrides }}
        section="managed"
        expanded={false}
        selectedSessionId={null}
        origin="mine"
        scope="all"
        sessionKey=""
        onToggle={noop}
        onOriginChange={noop}
        onScopeChange={noop}
        onSearchSession={noop}
        onCreateSession={noop}
        onSelectSession={noop}
        onLoadMore={noop}
        onToggleFavorite={noop}
        isFavoritePending={() => false}
        />,
    );
  };

  it.each([
    { engine: 'aicoding', templateName: '架构 Bot', templateType: 'generalCC' },
    { engine: 'aicoding', templateType: 'generalCC' },
    { engine: 'aicoding' },
    { engine: 'applicationCoding', templateName: '应用 Bot' },
    { engine: 'claude_code', templateName: 'Coding Bot', templateType: 'generalCC' },
  ])('AgentCoding 不论模板信息如何均展示统一标签：%j', (metadata) => {
    renderBadgeRow({ isAgentCodingBot: true, chatable: false, ...metadata });
    expect(screen.getByText('AgentCoding')).toBeInTheDocument();
    expect(screen.queryByText(metadata.templateName ?? 'Unspecified template name')).not.toBeInTheDocument();
    expect(screen.queryByText(metadata.templateType ?? 'Unspecified template type')).not.toBeInTheDocument();
  });

  it('普通 CC Bot 展示引擎标签而不是 AgentCoding', () => {
    renderBadgeRow({ engine: 'claude_code', isAgentCodingBot: false, templateType: 'normalCC' });
    expect(screen.getByText('ClaudeCode')).toBeInTheDocument();
    expect(screen.queryByText('AgentCoding')).not.toBeInTheDocument();
  });

  it('徽章与名称同行(#2990 形态),长类型使用标题剩余空间而不再受 35% 上限限制', () => {
    renderBadgeRow({
      displayName: '新tc 服务架构bot 天寻 2',
      isAgentCodingBot: true,
      chatable: false,
      templateName: '架构 Bot【快速】【异步持久化】',
    });
    const label = screen.getByText('AgentCoding');
    expect(label).toHaveClass('min-w-0', 'max-w-full', 'shrink-[4]', 'truncate');
    expect(label).not.toHaveClass('max-w-[min(100%,max(5rem,35%))]', 'shrink-0');
    expect(label.closest('[data-state="tooltip"]')).toBeNull();
    // 同容器水平排布:徽章直接挂名称兄弟位,不在下方独立行。
    expect(label.parentElement).toHaveClass('items-center', 'gap-1');
    expect(label.parentElement).not.toHaveClass('flex-col');
  });

  it('展开行徽章恒让位:操作组常驻(2026-12-21 点开即操作,反转 2026-11-05 徽章保留)', () => {
    const { container } = renderBotItem({ expanded: true, bot: { engine: 'openclaw' } });
    const badge = Array.from(container.querySelectorAll('span')).find((el) =>
      el.textContent === 'OpenClaw',
    ) as HTMLElement;
    // 展开即钉住操作组,徽章恒让位隐藏(与不可用行/选中行同款,代价至多选中+展开两行)。
    expect(badge).toHaveClass('hidden');
  });

  it('收起态徽章静默常显:仅悬停/聚焦/菜单开/触屏类让位,不强制 hidden', () => {
    const { container } = renderBotItem({ bot: { engine: 'openclaw' } });
    const badge = Array.from(container.querySelectorAll('span')).find((el) =>
      el.textContent === 'OpenClaw',
    ) as HTMLElement;
    expect(badge).not.toHaveClass('hidden');
    expect(badge.className).toContain('group-hover:hidden');
    expect(badge.className).toContain('group-focus-within:hidden');
    expect(badge.className).toContain('group-has-[[data-state=open]]:hidden');
    expect(badge.className).toContain('[@media(hover:none)]:hidden');
  });

  it('不可用 Bot 的常驻操作区同样令徽章恒定让位,无操作区行徽章不注入显隐类', () => {
    // 不可用 + 有「Bot 管理」入口(操作区常驻)→ 徽章恒定 hidden。
    const { container: unavailable } = renderBotItem({
      bot: { status: 'FAILED', spaceId: '101', engine: 'openclaw' },
      onOpenBotManagement: noop,
    });
    const unavailableBadge = Array.from(unavailable.querySelectorAll('span')).find((el) =>
      el.textContent === 'OpenClaw',
    ) as HTMLElement;
    expect(unavailableBadge).toHaveClass('hidden');
    // chatable=false 且无菜单 → 无操作区,徽章不带任何让位类。
    const { container: bare } = renderBotItem({ bot: { chatable: false, engine: 'openclaw' } });
    const bareBadge = Array.from(bare.querySelectorAll('span')).find((el) =>
      el.textContent === 'OpenClaw',
    ) as HTMLElement;
    expect(bareBadge).not.toHaveClass('hidden');
    expect(bareBadge.className).not.toContain('group-hover:hidden');
  });

  it.each([
    ['openclaw', 'OpenClaw'],
    ['teclaw', 'TEClaw'],
    ['claude_code', 'ClaudeCode'],
    ['hermes', 'Hermes'],
  ] as const)('引擎 %s 徽章保留完整展示下限并与 Bot 管理同源', (engine, label) => {
    renderBadgeRow({ engine });
    expect(screen.getByText(label)).toHaveClass(
      'max-w-full',
      'shrink-[4]',
      'truncate',
      'bg-muted',
      'text-muted-foreground',
    );
  });

  it('操作按钮侵入后内容不足 8.5rem 时,tag 先降级隐藏而名称保住最小可视宽', () => {
    const { container } = renderBadgeRow({ isAgentCodingBot: true, templateName: 'ClaudeCode' });
    const title = Array.from(container.querySelectorAll('span')).find((el) =>
      el.className.includes('min-w-12'),
    ) as HTMLElement;
    const tag = screen.getByText('AgentCoding');
    // 静态布局契约:container query 以扣除 4 按钮让位(pr-[112px])后的内容盒为宽度,
    // 不足时 tag 降级,不再用 80px 下限挤压 Bot 名称。
    expect(title).toHaveClass('min-w-12', 'truncate');
    expect(title).not.toHaveClass('flex-1');
    expect(tag).toHaveClass('@max-[8.5rem]/conversation-bot-title:hidden');
    // 不是无条件隐藏:默认态(topbar/操作区未让位)仍由宽度足够时保留,
    // 只有容器查询命中窄态才降级。
    expect(tag).not.toHaveClass('hidden');
  });

  it('AgentCoding 统一类型标签，色彩仍取默认中性底', () => {
    renderBadgeRow({ isAgentCodingBot: true, chatable: false, engine: 'claude_code', templateName: 'Coding Bot' });
    // 对话页使用统一类型名称，颜色仍与 Bot 管理「标签」列同源。
    expect(screen.getByText('AgentCoding')).toHaveClass('bg-muted', 'text-muted-foreground');
  });

  it('未知引擎徽章同为中性色（不给未识别 Bot 涂装误导色）', () => {
    renderBadgeRow({ engine: 'unknown_engine' });
    expect(screen.getByText('unknown_engine')).toHaveClass('bg-muted', 'text-muted-foreground');
  });
});

describe('ConversationBotItem 非运行中好友服务 Bot', () => {
  it('置灰、屏蔽点击及已展开的会话和操作入口，悬停提示原因', async () => {
    const { onToggle } = renderBotItem({
      section: 'friend',
      expanded: true,
      bot: { botType: 'service', onlineAvailable: false, status: 'ACTIVE' },
    });
    const row = screen.getByRole('button', { name: '测试 Bot' }).parentElement as HTMLElement;
    expect(row).toHaveAttribute('aria-disabled', 'true');
    expect(row).toHaveClass('opacity-60');
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('会话列表：测试 Bot')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '新建会话' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '搜索会话' })).not.toBeInTheDocument();
    fireEvent.pointerMove(row, { pointerType: 'mouse' });
    await waitFor(() => expect(screen.getByRole('tooltip')).toHaveTextContent('该服务 Bot 尚未处于正式运行状态'));
  });

  it.each([
    ['friend', 'service', true],
    ['friend', 'service', null],
    ['friend', 'service', undefined],
    ['friend', 'personal', false],
    ['friend', undefined, false],
    ['managed', 'service', false],
    ['team', 'service', false],
  ] as const)('%s botType=%p onlineAvailable=%p 不触发好友服务禁用规则', (section, botType, onlineAvailable) => {
    const { onToggle } = renderBotItem({ section, bot: { botType, onlineAvailable, status: 'ACTIVE' } });
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(document.querySelector('div[aria-disabled="true"]')).toBeNull();
  });
});

describe('ConversationBotItem 好友 Bot 详情解析失败(2026-12-21 统一判定补齐)', () => {
  it('详情未解析好友 Bot:整行置灰禁用,悬停提示通用原因,不叠加按钮级 opacity-50', async () => {
    const { onToggle } = renderBotItem({
      section: 'friend',
      expanded: true,
      bot: { detailsResolved: false, chatable: false },
    });
    const row = document.querySelector('div[aria-disabled="true"]') as HTMLElement;
    expect(row).toBeTruthy();
    expect(row).toHaveClass('opacity-60');
    // 灰度统一:unavailable 行只走行级 opacity-60 单档,主按钮不再叠加 opacity-50。
    const mainButton = screen.getByRole('button', { name: '测试 Bot' });
    expect(mainButton).not.toHaveClass('opacity-50');
    fireEvent.click(mainButton);
    expect(onToggle).not.toHaveBeenCalled();
    fireEvent.pointerMove(row, { pointerType: 'mouse' });
    fireEvent.focusIn(row);
    await waitFor(() =>
      expect(screen.getByText('该 Bot 详情暂时无法获取，可能已下线或被删除，可刷新重试')).toBeInTheDocument(),
    );
  });

  it('detailsResolved 缺省(undefined)不触发详情失败分支,行为保持可展开', () => {
    const { onToggle } = renderBotItem({ section: 'friend', bot: { detailsResolved: undefined } });
    fireEvent.click(screen.getByRole('button', { name: '测试 Bot' }));
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(document.querySelector('div[aria-disabled="true"]')).toBeNull();
  });

  it('仅 chatable=false(无判定命中)的行维持按钮级 opacity-50 灰档与无提示不变', () => {
    renderBotItem({ bot: { chatable: false } });
    const mainButton = screen.getByRole('button', { name: '测试 Bot' });
    expect(mainButton).toHaveClass('opacity-50');
    expect(document.querySelector('div[aria-disabled="true"]')).toBeNull();
  });
});

describe('ConversationBotItem「移除好友」入口(移除好友 PRD R6/R17)', () => {
  it('好友分组提供「移除好友」入口,点击透传该 Bot', () => {
    const onRemoveFriend = jest.fn();
    renderBotItem({ section: 'friend', onRemoveFriend });
    fireEvent.click(screen.getByRole('button', { name: '移除好友' }));
    expect(onRemoveFriend).toHaveBeenCalledTimes(1);
    expect(onRemoveFriend).toHaveBeenCalledWith(expect.objectContaining({ botId: 'bot-1' }));
  });

  it('未提供移除回调时好友分组不渲染入口(装配层缺省)', () => {
    renderBotItem({ section: 'friend' });
    expect(screen.queryByRole('button', { name: '移除好友' })).not.toBeInTheDocument();
  });

  it.each(['managed', 'team'] as const)('%s 分组即使提供回调也不渲染移除入口(R6 权限归属)', (section) => {
    renderBotItem({ section, onRemoveFriend: jest.fn() });
    expect(screen.queryByRole('button', { name: '移除好友' })).not.toBeInTheDocument();
  });

  it('不可用好友 Bot 仍提供移除入口且可执行(R17 移除不依赖 Bot 服务可用性)', () => {
    const onRemoveFriend = jest.fn();
    renderBotItem({ section: 'friend', bot: { status: 'FAILED' }, onRemoveFriend });
    expect(screen.getByRole('button', { name: '移除好友' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '移除好友' }));
    expect(onRemoveFriend).toHaveBeenCalledTimes(1);
  });

  it('不可用好友 Bot 的移除入口常驻显示(与「Bot 管理」运维直达同款 opacity-100)', () => {
    renderBotItem({ section: 'friend', bot: { status: 'FAILED' }, onRemoveFriend: jest.fn() });
    const removeButton = screen.getByRole('button', { name: '移除好友' });
    expect(removeButton.className).toContain('opacity-100');
  });
});


describe('ConversationBotItem Caller 徽章 PRD 样式', () => {
  it.each(['managed', 'team', 'friend'] as const)('%s 分组保留蓝色 Caller 徽章及头像前箭头', (section) => {
    renderBotItem({
      section, expanded: true,
      bot: { engine: 'openclaw', callType: 'caller', botType: 'service', status: 'ACTIVE', onlineAvailable: true },
    });
    const label = screen.getByText('Caller 模式');
    expect(label).toHaveClass('bg-brand/10', 'text-brand', 'font-medium', 'shrink-0');
    expect(label).not.toHaveClass('bg-muted', 'text-muted-foreground', 'hidden');
    const row = screen.getByRole('button', { name: '测试 Bot' });
    const arrow = row.querySelector('svg.lucide-chevron-right')!;
    expect(arrow.parentElement?.firstElementChild).toBe(arrow);
    expect(arrow).toHaveClass('rotate-90');
    const name = screen.getByText('测试 Bot');
    expect(name).toHaveClass('min-w-0', '@min-[7rem]/conversation-bot-title:min-w-12');
  });
});
