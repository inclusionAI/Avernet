import type { BotEditorSkill } from '@/domain/botEditor';
import { getCapabilities } from '@/capabilities';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { useEffect, useRef, useState } from 'react';

/** 弹窗独立分页状态；不与能力市场页面共享搜索或选中态。 */
export function useSkillCenterPicker(enabled: boolean, keyword: string) {
  const [items, setItems] = useState<BotEditorSkill[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [hasMore, setHasMore] = useState(false);
  const [revision, setRevision] = useState(0);
  const sequence = useRef(0);
  const page = useRef(0);
  const busy = useRef(false);
  // 打开弹窗打点（open_skill_panel，语雀点名的 skillcenter 慢点操作）：只测"开窗后
  // 第一轮列表加载"；弹窗内后续关键字搜索/加载更多不属"打开"口径，不起闩。
  const perfPrevEnabled = useRef(false);
  const perfOpRef = useRef<string | null>(null);

  useEffect(() => {
    const seq = ++sequence.current;
    page.current = 0;
    busy.current = true;
    setItems([]);
    setError('');
    setHasMore(false);
    setLoading(enabled);
    const justOpened = enabled && !perfPrevEnabled.current;
    perfPrevEnabled.current = enabled;
    if (!enabled) return;
    if (justOpened) perfOpRef.current = getCapabilities().perfTelemetry.actionStart('open_skill_panel');
    const perfOp = perfOpRef.current;
    const finishPerf = (terminal: 'success' | 'failed' | 'cancelled', failStage?: string) => {
      if (!perfOp) return;
      perfOpRef.current = null;
      getCapabilities().perfTelemetry.actionEnd(perfOp, terminal, failStage);
    };
    const timer = setTimeout(async () => {
      try {
        const result = await botEditorService.searchSkillCenterSkills(keyword.trim(), 1);
        if (seq !== sequence.current) return finishPerf('cancelled');
        setItems(result.items);
        setHasMore(result.hasMore);
        page.current = 1;
        finishPerf('success');
      } catch (err) {
        if (seq === sequence.current) setError(err instanceof Error ? err.message : '加载失败');
        finishPerf('failed', 'request');
      } finally {
        if (seq === sequence.current) {
          busy.current = false;
          setLoading(false);
        }
      }
    }, 300);
    return () => {
      clearTimeout(timer);
      sequence.current += 1;
      // 卸载/关窗/换词 overtaken 首轮：用户视角该弹窗体验已终止（关窗=取消口径；
      // 换词作废在途请求由新一轮 effect 重建列表，首开样本以 cancelled 收口不造假 success）。
      if (perfOpRef.current === perfOp) finishPerf('cancelled');
    };
  }, [enabled, keyword, revision]);

  const loadMore = async () => {
    if (!enabled || busy.current || !hasMore) return;
    const seq = sequence.current;
    const next = page.current + 1;
    busy.current = true;
    setLoading(true);
    setError('');
    try {
      const result = await botEditorService.searchSkillCenterSkills(keyword.trim(), next);
      if (seq !== sequence.current) return;
      setItems((current) => {
        const seen = new Set(current.map((item) => item.id));
        return [
          ...current,
          ...result.items.filter((item) => {
            if (seen.has(item.id)) return false;
            seen.add(item.id);
            return true;
          }),
        ];
      });
      setHasMore(result.hasMore);
      page.current = next;
    } catch (err) {
      if (seq === sequence.current) setError(err instanceof Error ? err.message : '加载更多失败');
    } finally {
      if (seq === sequence.current) {
        busy.current = false;
        setLoading(false);
      }
    }
  };
  return {
    items,
    loading,
    error,
    hasMore,
    loadMore,
    retry: () => {
      if (page.current > 0) void loadMore();
      else setRevision((value) => value + 1);
    },
  };
}
