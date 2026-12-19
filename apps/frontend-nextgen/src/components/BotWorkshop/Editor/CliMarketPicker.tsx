import { getCapabilities } from '@/capabilities';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import type { BotEditorCli } from '@/domain/botEditor';
import { botWorkshopCliService } from '@/services/botWorkshop/botWorkshopCliService';
import { ExternalLink, Search, Terminal } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { PickerLoadMore } from './PickerLoadMore';

interface CliMarketPickerProps {
  open: boolean;
  editable: boolean;
  existingIds: string[];
  kindSelector?: ReactNode;
  onOpenChange: (open: boolean) => void;
  onAdd: (item: BotEditorCli) => Promise<void>;
}

export function CliMarketPicker({
  open,
  editable,
  existingIds,
  kindSelector,
  onOpenChange,
  onAdd,
}: CliMarketPickerProps) {
  const [keyword, setKeyword] = useState('');
  // 滚动加载：page 为「已请求页码」，搜索/重试停在 1，哨兵推进 page 触发下一页追加。
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<BotEditorCli[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  // 正在添加的卡片 code：提交期间全局禁用其它卡片，spinner 只锚定在点击的那张上。
  const [addingCode, setAddingCode] = useState<string>();
  const [searchError, setSearchError] = useState('');
  const [addError, setAddError] = useState('');
  const [revision, setRevision] = useState(0);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setSearchError('');
    const timer = setTimeout(async () => {
      try {
        const result = await botWorkshopCliService.searchMarket(keyword.trim(), page);
        if (cancelled) return;
        // page>1 为滚动续读：按 code 去重后追加；page=1 为新搜索，整表替换。
        if (page > 1) {
          setItems((current) => {
            const seen = new Set(current.map((item) => item.code));
            return [
              ...current,
              ...result.items.filter((item) => {
                if (seen.has(item.code)) return false;
                seen.add(item.code);
                return true;
              }),
            ];
          });
        } else {
          setItems(result.items);
        }
        setHasMore(result.hasMore);
      } catch (error) {
        if (!cancelled) setSearchError(error instanceof Error ? error.message : '市场 CLI 加载失败');
      } finally {
        if (!cancelled) setLoading(false);
      }
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [keyword, open, page, revision]);

  const add = async (item: BotEditorCli) => {
    setSubmitting(true);
    setAddingCode(item.code);
    setAddError('');
    try {
      await onAdd(item);
      onOpenChange(false);
    } catch (error) {
      setAddError(error instanceof Error ? error.message : 'CLI 添加失败');
    } finally {
      setSubmitting(false);
      setAddingCode(undefined);
    }
  };

  return (
    <Modal
      open={open}
      onOpenChange={(next) => {
        if (!submitting) onOpenChange(next);
      }}
    >
      <ModalContent size="lg" className="flex max-h-[calc(100dvh-2rem)] flex-col overflow-hidden">
        <ModalHeader className="shrink-0">
          <ModalTitle>添加 CLI</ModalTitle>
          <ModalDescription>从市场选择 CLI，加入当前能力集。</ModalDescription>
        </ModalHeader>
        {kindSelector}
        <div className="relative">
          <Search aria-hidden className="absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            className="pl-9"
            aria-label="搜索市场 CLI"
            placeholder="搜索市场 CLI"
            maxLength={100}
            value={keyword}
            onChange={(event) => {
              setLoading(true);
              setKeyword(event.target.value);
              setPage(1);
            }}
          />
        </div>
        {addError && (
          <p role="alert" className="text-sm text-destructive">
            {addError}
          </p>
        )}
        <div ref={scrollRef} className="app-scrollbar min-h-0 flex-1 space-y-2 overflow-y-auto">
          {/* 滚动续读期间保留已加载列表，仅首屏（空列表）落在整块 loading/错误态上。 */}
          {loading && !items.length ? (
            <p role="status" className="py-10 text-center text-xs text-muted-foreground">
              正在加载市场 CLI…
            </p>
          ) : searchError && !items.length ? (
            <div className="flex items-center gap-2">
              <p role="alert" className="text-sm text-destructive">
                {searchError}
              </p>
              <Button size="sm" variant="ghost" onClick={() => setRevision((value) => value + 1)}>
                重新加载
              </Button>
            </div>
          ) : items.length ? (
            <>
              {/* 滚动续读失败要可见可重试：列表保底展示，错误行内提示，重试从断点页续拉。 */}
              {searchError ? (
                <div className="flex items-center gap-2">
                  <p role="alert" className="text-xs text-destructive">
                    {searchError}
                  </p>
                  <Button size="sm" variant="ghost" onClick={() => setRevision((value) => value + 1)}>
                    重新加载
                  </Button>
                </div>
              ) : null}
              {/* 与 Skill/MCP 弹窗同栅格：断点以下单列，sm 起一行两列。 */}
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {items.map((item) => {
                  const added = existingIds.includes(item.code);
                  // 外部详情链接由 capability 插槽注入（Open Core 默认 null 不渲染，零行为变化）。
                  const detailUrl = getCapabilities().getBotCliPickerDetailUrl(item).value;
                  return (
                    <div
                      key={item.code}
                      className="flex items-center justify-between gap-3 rounded-md border border-border bg-card p-3"
                    >
                      <div className="flex min-w-0 items-start gap-2">
                        <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-md bg-muted">
                          <Terminal className="size-4" aria-hidden />
                        </span>
                        <div className="min-w-0">
                          <p className="m-0 flex items-center gap-2">
                            <span className="truncate text-xs font-medium">{item.name}</span>
                            {item.version ? <Badge>{item.version}</Badge> : null}
                            {added ? <Badge tone="primary">已添加</Badge> : null}
                          </p>
                          {item.description ? (
                            <p className="mt-1 line-clamp-2 text-xs font-normal text-muted-foreground">
                              {item.description}
                            </p>
                          ) : null}
                          {item.command ? (
                            <code className="break-all text-xs text-muted-foreground">{item.command}</code>
                          ) : null}
                          {detailUrl ? (
                            <Button
                              variant="link"
                              className="mt-1 h-auto w-fit justify-start px-0 py-0 text-xs"
                              aria-label={`查看${item.name} CLI 详情`}
                              onClick={() => window.open(detailUrl, '_blank', 'noopener,noreferrer')}
                            >
                              <ExternalLink className="size-3" aria-hidden /> 查看 CLI 详情
                            </Button>
                          ) : null}
                        </div>
                      </div>
                      <Button
                        size="sm"
                        aria-label={added ? `${item.name}已在能力集` : `添加${item.name}`}
                        disabled={!editable || added || submitting}
                        loading={submitting && addingCode === item.code}
                        onClick={() => void add(item)}
                      >
                        {added ? '已添加' : '添加'}
                      </Button>
                    </div>
                  );
                })}
              </div>
              <PickerLoadMore
                rootRef={scrollRef}
                hasMore={hasMore && !searchError}
                loading={loading}
                onLoadMore={() => setPage((current) => current + 1)}
              />
            </>
          ) : (
            <Empty compact title="暂无市场 CLI" description="请更换搜索条件。" />
          )}
        </div>
        <ModalFooter className="shrink-0 border-t border-divider pt-4">
          <Button variant="secondary" disabled={submitting} onClick={() => onOpenChange(false)}>
            关闭
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
