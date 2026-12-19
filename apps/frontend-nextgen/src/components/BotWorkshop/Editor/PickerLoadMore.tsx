import { Button } from '@/components/ui/Button';
import { Loader2 } from 'lucide-react';
import { useEffect, useRef, type RefObject } from 'react';

interface PickerLoadMoreProps {
  /** 弹窗内容区滚动容器（IntersectionObserver root）；未挂载时退化为视口。 */
  rootRef: RefObject<HTMLElement | null>;
  /** 是否还有下一页（驱动哨兵；false 时整块不渲染）。 */
  hasMore: boolean;
  loading?: boolean;
  onLoadMore: () => void;
}

/**
 * 能力弹窗滚动加载哨兵：进入视口自动加载下一页；「加载更多」按钮兜底（键盘可达，
 * 且 jsdom 无 IntersectionObserver 时测试可走点击路径）。加载中显示状态行。
 * 哨兵在 loading 期间停止触发，避免连续请求；root 依赖弹窗内部滚动容器而非视口。
 */
export function PickerLoadMore({ rootRef, hasMore, loading = false, onLoadMore }: PickerLoadMoreProps) {
  const sentinelRef = useRef<HTMLDivElement>(null);
  const loadingRef = useRef(loading);
  loadingRef.current = loading;

  useEffect(() => {
    const root = rootRef.current;
    const sentinel = sentinelRef.current;
    if (!hasMore || loading || !sentinel || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry?.isIntersecting && !loadingRef.current) onLoadMore();
      },
      { root: root ?? null, rootMargin: '0px 0px 120px 0px', threshold: 0 },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMore, loading, onLoadMore, rootRef]);

  if (!hasMore) return null;
  return (
    <div
      ref={sentinelRef}
      role="status"
      aria-label={loading ? '正在加载更多' : '加载更多'}
      className="flex justify-center py-2"
    >
      {loading ? (
        <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
          <Loader2 className="size-3 animate-spin" aria-hidden /> 正在加载…
        </span>
      ) : (
        <Button size="sm" variant="ghost" className="text-xs text-muted-foreground" onClick={onLoadMore}>
          加载更多
        </Button>
      )}
    </div>
  );
}
