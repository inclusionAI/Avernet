import type { BotEditorMcp, BotEditorSkill } from '@/domain/botEditor';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import type { BotEditorService } from '@/services/botWorkshop/editorReadonlyGate';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export type McpCandidateQuery = { source: 'internal' | 'open-platform'; keyword?: string; page?: number };

export function useBotEditorCandidates(
  botId: string | null,
  spaceId?: string,
  ownerId?: string,
  // 依赖注入的编辑 service(经 editorReadonlyGate 门控);默认原 service 仅兜底独立直挂场景。
  service: BotEditorService = botEditorService,
) {
  const [availableMcps, setAvailableMcps] = useState<BotEditorMcp[]>([]);
  const [marketSkills, setMarketSkills] = useState<BotEditorSkill[]>([]);
  const [skillCenterSkills, setSkillCenterSkills] = useState<BotEditorSkill[]>([]);
  const [workshopSkills, setWorkshopSkills] = useState<BotEditorSkill[]>([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  // MCP 弹窗滚动加载：page>1 为续读（追加去重），hasMore 驱动底部哨兵。
  const [mcpCandidatesHasMore, setMcpCandidatesHasMore] = useState(false);
  const sequenceRef = useRef(0);

  useEffect(() => {
    sequenceRef.current += 1;
    setAvailableMcps([]);
    setMarketSkills([]);
    setSkillCenterSkills([]);
    setWorkshopSkills([]);
    setMcpCandidatesHasMore(false);
  }, [botId, ownerId]);

  /**
   * 打开 MCP 弹窗时同步清掉上一次的候选（含哨兵），并先行置 loading 桥接
   * 弹窗 300ms 防抖的空窗——避免短暂展示上一会话的旧列表。弹窗挂载后
   * 必定发起一轮新搜索接续该 loading。
   */
  const resetMcpCandidates = useCallback(() => {
    sequenceRef.current += 1;
    setAvailableMcps([]);
    setMcpCandidatesHasMore(false);
    setCandidatesLoading(true);
  }, []);

  const loadCapabilityCandidates = useCallback(
    async (kind: 'skill' | 'mcp', mcpQuery?: McpCandidateQuery) => {
      if (!botId) return;
      const sequence = ++sequenceRef.current;
      setCandidatesLoading(true);
      try {
        const candidates = await service.loadCapabilityCandidates(botId, spaceId, kind, mcpQuery, ownerId);
        if (sequence !== sequenceRef.current) return;
        if (kind === 'mcp') {
          // page>1 续读按 serverCode 去重后追加；page=1 重置为新搜索结果。
          if ((mcpQuery?.page ?? 1) > 1) {
            setAvailableMcps((current) => {
              const seen = new Set(current.map((item) => item.serverCode));
              return [
                ...current,
                ...candidates.availableMcps.filter((item) => {
                  if (seen.has(item.serverCode)) return false;
                  seen.add(item.serverCode);
                  return true;
                }),
              ];
            });
          } else {
            setAvailableMcps(candidates.availableMcps);
          }
          setMcpCandidatesHasMore(candidates.hasMore === true);
        } else {
          setMarketSkills(candidates.marketSkills);
          setSkillCenterSkills(candidates.skillCenterSkills);
          setWorkshopSkills(candidates.workshopSkills);
        }
      } catch (error) {
        if (sequence !== sequenceRef.current) return;
        // MCP 续读失败摘掉哨兵，避免滚动位置不变时反复重试同一断点页（重搜可恢复）。
        if (kind === 'mcp') setMcpCandidatesHasMore(false);
        toast.error(error instanceof Error ? error.message : '可选能力加载失败');
        throw error;
      } finally {
        if (sequence === sequenceRef.current) setCandidatesLoading(false);
      }
    },
    [botId, ownerId, spaceId, service],
  );

  return {
    availableMcps,
    marketSkills,
    skillCenterSkills,
    workshopSkills,
    candidatesLoading,
    loadCapabilityCandidates,
    mcpCandidatesHasMore,
    resetMcpCandidates,
  };
}
