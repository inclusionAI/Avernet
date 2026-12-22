import type { ParticipantView } from '@/domain/collaboration/types';
import {
  queryBotMemberClassifications,
  type BotMemberClassification,
} from '@/services/workspace/botClassificationService';
import { useEffect, useRef, useState } from 'react';

/**
 * 成员列表的服务 bot 分类与阶段（群管理/会话管理两面板共用）。
 *
 * 一次批量查询覆盖给定成员的全部 bot；非 bot 成员不出现在 Map 中。
 * 数据在成员集合（或选中群/会话带来的成员引用）变化时重取一次，不做轮询；
 * 批量接口在部署窗口内不可用时由 service 层自动降级为逐个单查，调用方无感。
 */
export function useParticipantClassifications(participants: ParticipantView[]) {
  const [classifications, setClassifications] = useState<Map<string, BotMemberClassification>>(
    () => new Map(),
  );
  const requests = useRef<symbol | null>(null);

  // 成员引用每次渲染都是新数组，用 bot actorId 集合做效应键避免打转。
  const actorIds = [...new Set(participants.filter((p) => p.kind === 'bot').map((p) => p.actorId))];
  const actorKey = JSON.stringify(actorIds);
  useEffect(() => {
    if (!actorIds.length) {
      requests.current = null;
      setClassifications(new Map());
      return;
    }
    const token = Symbol();
    const controller = new AbortController();
    requests.current = token;
    void queryBotMemberClassifications(actorIds, controller.signal)
      .then((result) => {
        // 过期响应（切换群/卸载后返回）直接丢弃。
        if (requests.current !== token || controller.signal.aborted) return;
        setClassifications(result);
      })
      .catch(() => {
        // service 层已保证降级路径静默；此处兜底只保留上一次结果。
      });
    return () => {
      controller.abort();
      if (requests.current === token) requests.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actorKey]);

  useEffect(() => {
    return () => {
      requests.current = null;
    };
  }, []);

  return classifications;
}
