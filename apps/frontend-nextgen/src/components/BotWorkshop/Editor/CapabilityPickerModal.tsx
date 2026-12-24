import { getCapabilities, type BotMcpPickerSource } from '@/capabilities';
import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Segmented } from '@/components/ui/Segmented';
import type { BotEditorMcp, BotEditorSkill } from '@/domain/botEditor';
import { useSkillCenterPicker } from '@/hooks/useSkillCenterPicker';
import { Search } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type ComponentProps, type ReactNode } from 'react';
import { CapabilityPickerItemCard, pickerItemId } from './CapabilityPickerItemCard';
import { CapabilityPickerLocalSkills } from './CapabilityPickerLocalSkills';
import { CliMarketPicker } from './CliMarketPicker';
import { PickerLoadMore } from './PickerLoadMore';
import { useLocalSkillFolderUpload } from './useLocalSkillFolderUpload';
import { useMcpPickerSources } from './useMcpPickerSources';

type Source = 'mine' | 'market' | 'workshop';
type MarketSource = 'skillcenter-market' | 'teamclaw-market';
type McpMarketSource = BotMcpPickerSource;
type PickerItem = BotEditorSkill | BotEditorMcp;

interface CapabilityPickerModalProps {
  kind: 'skill' | 'mcp';
  open: boolean;
  kindSelector?: ReactNode;
  marketItems: PickerItem[];
  skillCenterItems: BotEditorSkill[];
  workshopItems: PickerItem[];
  myItems: PickerItem[];
  existingIds: string[];
  loading?: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: (ids: string[], source: Source | MarketSource) => Promise<void>;
  onViewSkill?: (skill: BotEditorSkill) => void;
  onViewMcp?: (mcp: BotEditorMcp) => void;
  /** MCP 市场搜索（page 缺省 1；page>1 为滚动续读）。 */
  onSearchMcp?: (source: McpMarketSource, keyword: string, page?: number) => Promise<void>;
  /** MCP 市场搜索是否还有下一页（滚动哨兵驱动）。 */
  mcpHasMore?: boolean;
  onUploadFolder?: (files: File[]) => Promise<BotEditorSkill>;
  onUploadZip?: (file: File) => Promise<BotEditorSkill | void>;
  onLocalToggle?: (skill: BotEditorSkill) => Promise<void>;
  onLocalDelete?: (id: string) => Promise<void>;
  onLocalUpload?: (file: File) => Promise<BotEditorSkill | void>;
  editable?: boolean;
}

function SkillMcpPicker({
  kind,
  kindSelector,
  open,
  marketItems,
  workshopItems,
  myItems,
  existingIds,
  loading = false,
  onOpenChange,
  onConfirm,
  onViewSkill,
  onViewMcp,
  onSearchMcp,
  mcpHasMore = false,
  onUploadFolder,
  onUploadZip,
  onLocalToggle,
  onLocalDelete,
  onLocalUpload,
  editable = true,
}: CapabilityPickerModalProps) {
  const skillSources = getCapabilities().getBotSkillPickerSources().value;
  const sources: Source[] = kind === 'skill' ? skillSources : ['market'];
  const [source, setSource] = useState<Source>(() => sources[0] ?? 'mine');
  const [marketSource, setMarketSource] = useState<MarketSource>('skillcenter-market');
  const [mcpMarketSource, setMcpMarketSource] = useState<McpMarketSource>('internal');
  const [keyword, setKeyword] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  // 「我的 Skill」目录与 ZIP 上传（useLocalSkillFolderUpload）：预检/状态/错误提示收口。
  const { uploading, zipUploading, uploadError, submitDirectoryFiles, submitZipFile } = useLocalSkillFolderUpload(
    onUploadFolder,
    onUploadZip,
    setSelected,
  );
  const [deletingId, setDeletingId] = useState<string>();
  const searchMcpRef = useRef(onSearchMcp);
  searchMcpRef.current = onSearchMcp;
  // MCP 来源插槽（useMcpPickerSources）：选项按 capability 清单过滤，选中值归一到允许来源，
  // 搜索只发允许来源；描述文案随来源数自适应。
  const { mcpSourceOptions, activeMcpSource, mcpDescription } = useMcpPickerSources(mcpMarketSource);
  const remoteSearch = kind === 'skill' && source === 'market' && marketSource === 'skillcenter-market';
  const remoteMcpSearch = kind === 'mcp';
  // MCP 滚动加载：换词/换来源回到第 1 页，哨兵推进 page 续读（追加去重在 hook 层）。
  const [mcpPage, setMcpPage] = useState(1);
  const scrollRef = useRef<HTMLDivElement>(null);
  const skillCenter = useSkillCenterPicker(open && remoteSearch, keyword);
  // 网格 loading 口径：SkillCenter 列表由 useSkillCenterPicker 独立拉取
  // （candidatesLoading 只覆盖 TeamClaw/工坊与 MCP 候选），以其为准对齐首屏判定。
  const gridLoading = remoteSearch ? skillCenter.loading : loading;
  const items =
    kind === 'mcp'
      ? marketItems
      : source === 'mine'
      ? myItems
      : source === 'market'
      ? marketSource === 'skillcenter-market'
        ? skillCenter.items
        : marketItems
      : workshopItems;
  const visibleItems = useMemo(() => {
    if (remoteSearch || remoteMcpSearch) return items;
    const normalized = keyword.trim().toLowerCase();
    return items.filter(
      (item) => !normalized || `${item.name} ${item.description ?? ''}`.toLowerCase().includes(normalized),
    );
  }, [items, keyword, remoteMcpSearch, remoteSearch]);
  useEffect(() => {
    if (!open || kind !== 'mcp' || !searchMcpRef.current) return;
    setMcpPage(1);
    const timer = setTimeout(() => {
      void searchMcpRef.current?.(activeMcpSource, keyword.trim(), 1).catch(() => undefined);
    }, 300);
    return () => clearTimeout(timer);
  }, [kind, keyword, activeMcpSource, open]);
  /** MCP 滚动续读推进；重复触发由哨兵（loading 蔽）与 hook 的去重追加兜底。 */
  const loadMoreMcp = () => {
    const next = mcpPage + 1;
    setMcpPage(next);
    void searchMcpRef.current?.(activeMcpSource, keyword.trim(), next).catch(() => undefined);
  };
  /** 「我的 Skill」未添加卡片可删除（DELETE /openapi/v1/bots/{bot_id}/skills/{skill_id}，onLocalDelete 由页面层实现并刷新列表）。 */
  const canDeleteMine = kind === 'skill' && source === 'mine' && editable && Boolean(onLocalDelete);
  const deleteMySkill = async (id: string) => {
    if (!onLocalDelete || deletingId) return; // 有删除进行中时忽略新请求，避免并发重复 DELETE
    setDeletingId(id);
    try {
      await onLocalDelete(id);
      setSelected((current) => current.filter((value) => value !== id)); // 删除成功后同步清除勾选，避免提交已删项
    } catch {
      // 页面层 act 失败时已 toast，吞掉重抛避免未处理拒绝
    } finally {
      setDeletingId(undefined);
    }
  };
  const close = () => {
    setSelected([]);
    setKeyword('');
    uploadError.setMessage('');
    onOpenChange(false);
  };
  const submit = async () => {
    setSubmitting(true);
    try {
      await onConfirm(selected, source === 'market' && kind === 'skill' ? marketSource : source);
      close();
    } finally {
      setSubmitting(false);
    }
  };
  return (
    <Modal open={open} onOpenChange={(next) => (next ? onOpenChange(true) : close())}>
      <ModalContent size="lg" className="flex max-h-[calc(100dvh-2rem)] flex-col overflow-hidden">
        <ModalHeader className="shrink-0">
          <ModalTitle>添加 {kind === 'skill' ? 'Skill' : 'MCP'}</ModalTitle>
          <ModalDescription>
            {kind === 'mcp'
              ? mcpDescription
              : kind === 'skill' && sources.length === 1
              ? '从我的 Skill 中选择，可一次添加多个能力。'
              : '从市场或能力工坊选择，可一次添加多个能力。'}
          </ModalDescription>
        </ModalHeader>
        {kindSelector}
        <div ref={scrollRef} className="app-scrollbar min-h-0 flex-1 space-y-4 overflow-y-auto">
          {/* 来源切换器：仅多来源时渲染——单来源（MCP 恒为市场；Open Core Skill 仅「我的」）
              保留一个永远选中的孤悬选项无切换意义，弹窗描述与搜索 placeholder 已交代范围。 */}
          {sources.length > 1 && (
            <Segmented
              value={source}
              onChange={(value) => {
                setSource(value as Source);
                setSelected([]);
                setKeyword('');
              }}
              options={[
                { value: 'market', label: kind === 'skill' ? '引用市场 Skill' : '引用市场 MCP' },
                ...(kind === 'skill' ? [{ value: 'workshop' as const, label: '引用空间 Skill' }] : []),
                ...(kind === 'skill' ? [{ value: 'mine' as const, label: '我的 Skill' }] : []),
              ].filter((option) => sources.includes(option.value as Source))}
              className="w-fit"
            />
          )}
          {kind === 'skill' && source === 'market' ? (
            <Segmented
              value={marketSource}
              onChange={(value) => {
                setMarketSource(value);
                setSelected([]);
                setKeyword('');
              }}
              options={[
                { value: 'skillcenter-market', label: 'SkillCenter' },
                { value: 'teamclaw-market', label: 'TeamClaw' },
              ]}
              className="w-fit"
            />
          ) : null}
          {/* MCP 一级来源 Segmented：选项由 getBotMcpPickerSources 过滤（部署 overlay 可收窄）；
              仅剩单一来源时不渲染切换器（默认全量两来源，Open Core 行为不变）。 */}
          {kind === 'mcp' && mcpSourceOptions.length > 1 ? (
            <Segmented
              value={activeMcpSource}
              onChange={(value) => {
                setMcpMarketSource(value);
                setSelected([]);
                setKeyword('');
              }}
              options={mcpSourceOptions}
              className="w-fit"
            />
          ) : null}
          <CapabilityPickerLocalSkills
            visible={kind === 'skill' && source === 'mine'}
            skills={myItems as BotEditorSkill[]}
            editable={editable}
            uploading={uploading}
            zipUploading={zipUploading}
            error={uploadError.message}
            onUploadFolder={onUploadFolder ? submitDirectoryFiles : undefined}
            onUploadZip={onUploadZip ? submitZipFile : undefined}
            onUploadError={uploadError.setMessage}
            onLocalToggle={onLocalToggle}
            onLocalDelete={onLocalDelete}
            onLocalUpload={onLocalUpload}
          />
          <div className="relative">
            <Search aria-hidden className="absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              className="pl-9"
              value={keyword}
              onChange={(event) => setKeyword(event.target.value)}
              placeholder={`搜索${source === 'mine' ? '我的' : source === 'market' ? '市场' : '能力工坊'}中的 ${
                kind === 'skill' ? 'Skill' : 'MCP'
              }`}
            />
          </div>
          {remoteSearch ? (
            <div className="text-xs text-muted-foreground" role="status">
              已选 {selected.length}/20，单次最多添加 20 个 Skill
              {skillCenter.loading ? ' · 加载中…' : ''}
              {skillCenter.error ? (
                <>
                  <span role="alert">{skillCenter.error}</span>
                  <Button variant="ghost" onClick={skillCenter.retry}>
                    重试
                  </Button>
                </>
              ) : null}
            </div>
          ) : null}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {/* 滚动续读期间保留已加载列表，仅首屏（空列表）落在整块 loading 态上。 */}
            {gridLoading && !visibleItems.length ? (
              <div className="col-span-full py-10 text-center text-xs text-muted-foreground" role="status">
                正在加载可引用的 {kind === 'skill' ? 'Skill' : 'MCP'}…
              </div>
            ) : visibleItems.length ? (
              visibleItems.map((item) => {
                const id = pickerItemId(item);
                const active = selected.includes(id);
                const alreadyAdded = existingIds.includes(id);
                return (
                  <CapabilityPickerItemCard
                    key={id}
                    item={item}
                    kind={kind}
                    active={active}
                    alreadyAdded={alreadyAdded}
                    selectionDisabled={alreadyAdded || (remoteSearch && selected.length >= 20 && !active)}
                    onDelete={canDeleteMine ? () => void deleteMySkill(id) : undefined}
                    deleting={deletingId === id}
                    onSelect={() =>
                      setSelected((current) => (active ? current.filter((value) => value !== id) : [...current, id]))
                    }
                    onViewSkill={onViewSkill}
                    onViewMcp={onViewMcp}
                  />
                );
              })
            ) : (
              <div className="col-span-full">
                <Empty compact title="暂无可添加能力" description="请更换来源或搜索条件。" />
              </div>
            )}
          </div>
          {/* 滚动加载哨兵：SkillCenter 走本地 hook 续读，MCP 走 onSearchMcp(page) 续读。 */}
          {remoteSearch ? (
            <PickerLoadMore
              rootRef={scrollRef}
              hasMore={skillCenter.hasMore}
              loading={skillCenter.loading}
              onLoadMore={() => void skillCenter.loadMore()}
            />
          ) : null}
          {remoteMcpSearch ? (
            <PickerLoadMore
              rootRef={scrollRef}
              hasMore={mcpHasMore}
              loading={loading}
              onLoadMore={loadMoreMcp}
            />
          ) : null}
        </div>
        <ModalFooter className="shrink-0 border-t border-divider pt-4">
          <Button variant="secondary" onClick={close}>
            取消
          </Button>
          <Button disabled={!selected.length || submitting} loading={submitting} onClick={() => void submit()}>
            添加{selected.length ? `（${selected.length}）` : ''}
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}

type CliPickerProps = { kind: 'cli' } & ComponentProps<typeof CliMarketPicker>;

export function CapabilityPickerModal(props: CapabilityPickerModalProps | CliPickerProps) {
  return props.kind === 'cli' ? <CliMarketPicker {...props} /> : <SkillMcpPicker {...props} />;
}
