import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import type { BotEditorCli } from '@/domain/botEditor';
import { botWorkshopCliService } from '@/services/botWorkshop/botWorkshopCliService';
import { useEffect, useState, type ReactNode } from 'react';

interface CliMarketPickerProps {
  open: boolean;
  editable: boolean;
  existingIds: string[];
  kindSelector?: ReactNode;
  restoreDefault?: boolean;
  onOpenChange: (open: boolean) => void;
  onAdd: (item: BotEditorCli) => Promise<void>;
}

export function CliMarketPicker({
  open,
  editable,
  existingIds,
  kindSelector,
  restoreDefault,
  onOpenChange,
  onAdd,
}: CliMarketPickerProps) {
  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<BotEditorCli[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [searchError, setSearchError] = useState('');
  const [addError, setAddError] = useState('');
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setSearchError('');
    const timer = setTimeout(async () => {
      try {
        const result = await botWorkshopCliService.searchMarket(keyword.trim(), page);
        if (cancelled) return;
        setItems(result.items);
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
    setAddError('');
    try {
      await onAdd(item);
      onOpenChange(false);
    } catch (error) {
      setAddError(error instanceof Error ? error.message : 'CLI 添加失败');
    } finally {
      setSubmitting(false);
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
          <ModalTitle>{restoreDefault ? '恢复默认 CLI' : '添加 CLI'}</ModalTitle>
          <ModalDescription>
            {restoreDefault
              ? '选择适用于当前 Bot 的系统默认 CLI，恢复其默认成员身份。'
              : '从市场选择 CLI，加入当前能力集。'}
          </ModalDescription>
        </ModalHeader>
        {kindSelector}
        <Input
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
        {addError && (
          <p role="alert" className="text-sm text-destructive">
            {addError}
          </p>
        )}
        <div className="app-scrollbar min-h-0 flex-1 space-y-2 overflow-y-auto">
          {loading ? (
            <p role="status" className="text-sm text-muted-foreground">
              正在加载市场 CLI…
            </p>
          ) : searchError ? (
            <div className="flex items-center gap-2">
              <p role="alert" className="text-sm text-destructive">
                {searchError}
              </p>
              <Button size="sm" variant="ghost" onClick={() => setRevision((value) => value + 1)}>
                重新加载
              </Button>
            </div>
          ) : items.length ? (
            items.map((item) => {
              const added = existingIds.includes(item.code);
              const action = restoreDefault ? '恢复' : '添加';
              return (
                <div
                  key={item.code}
                  className="flex items-center justify-between gap-3 rounded-lg border border-border bg-card p-3"
                >
                  <div className="min-w-0">
                    <p className="m-0 break-words text-sm font-medium">{item.name}</p>
                    {item.command && <code className="break-all text-xs text-muted-foreground">{item.command}</code>}
                  </div>
                  <Button
                    size="sm"
                    aria-label={added ? `${item.name}已在能力集` : `${action}${item.name}`}
                    disabled={!editable || added || submitting}
                    onClick={() => void add(item)}
                  >
                    {added ? '已添加' : action}
                  </Button>
                </div>
              );
            })
          ) : (
            <Empty compact title="暂无市场 CLI" description="请更换搜索条件。" />
          )}
        </div>
        <ModalFooter className="shrink-0 border-t border-divider pt-4">
          {(page > 1 || hasMore) && (
            <>
              <Button
                variant="outline"
                disabled={loading || submitting || page === 1}
                onClick={() => setPage((value) => value - 1)}
              >
                上一页
              </Button>
              <Button
                variant="outline"
                disabled={loading || submitting || !hasMore}
                onClick={() => setPage((value) => value + 1)}
              >
                下一页
              </Button>
            </>
          )}
          <Button variant="secondary" disabled={submitting} onClick={() => onOpenChange(false)}>
            关闭
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
