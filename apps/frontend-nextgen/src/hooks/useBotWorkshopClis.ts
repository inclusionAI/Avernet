import type { BotCapabilitySet, BotEditorCli, BotEditorCliState } from '@/domain/botEditor';
import {
  botWorkshopCliService as service,
  isCliEngineOutdatedError,
  isCliEngineUnsupportedError,
} from '@/services/botWorkshop/botWorkshopCliService';
import { useEffect, useRef, useState } from 'react';

const POLL_DELAY = 2_000;

// 'engine_unsupported' is the bot's engine type: no CLI now and none after a
// reload either, so the page offers no retry where the other two recover.
export type BotWorkshopCliStateError = 'engine_outdated' | 'engine_unsupported' | 'load_failed';

export function useBotWorkshopClis(
  botId: string | undefined,
  ownerId: string | undefined,
  sets: BotCapabilitySet[],
  serviceBot: boolean,
) {
  const [members, setMembers] = useState<Record<string, BotEditorCli[]>>({});
  const [states, setStates] = useState<BotEditorCliState[]>([]);
  const [memberError, setMemberError] = useState(false);
  const [stateError, setStateError] = useState<BotWorkshopCliStateError | null>(null);
  const [memberRevision, setMemberRevision] = useState(0);
  const [stateRevision, setStateRevision] = useState(0);
  const [pendingCliCodes, setPendingCliCodes] = useState<ReadonlySet<string>>(() => new Set());
  const [busy, setBusy] = useState(false);
  const writing = useRef(false);

  useEffect(() => {
    if (!botId) {
      setMembers({});
      setMemberError(false);
      setPendingCliCodes(new Set());
      return;
    }
    let cancelled = false;
    void Promise.allSettled(
      sets.map(async (set) => ({
        id: set.id,
        items: await service.listMembers(botId, set.id, ownerId),
      })),
    ).then((results) => {
      if (cancelled) return;
      setMembers(
        Object.fromEntries(
          results.flatMap((result) => (result.status === 'fulfilled' ? [[result.value.id, result.value.items]] : [])),
        ),
      );
      setMemberError(results.some((result) => result.status === 'rejected'));
      setPendingCliCodes(new Set());
    });
    return () => {
      cancelled = true;
    };
  }, [botId, ownerId, sets, memberRevision]);

  useEffect(() => {
    if (!botId) {
      setStates([]);
      setStateError(null);
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const next = await service.listStates(botId, serviceBot, ownerId);
        if (cancelled) return;
        setStates(next);
        setStateError(null);
        if (next.some((item) => item.status === 'pending' || item.status === 'running')) {
          timer = setTimeout(() => void load(), POLL_DELAY);
        }
      } catch (error) {
        if (!cancelled) {
          setStateError(
            isCliEngineUnsupportedError(error)
              ? 'engine_unsupported'
              : isCliEngineOutdatedError(error)
                ? 'engine_outdated'
                : 'load_failed',
          );
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [botId, ownerId, serviceBot, sets, stateRevision]);

  const refreshStates = () => setStateRevision((value) => value + 1);
  const refreshMembers = () => setMemberRevision((value) => value + 1);
  const write = async (work: (id: string) => Promise<void>) => {
    if (!botId || writing.current) throw new Error('当前无法修改 CLI，请稍后重试。');
    writing.current = true;
    setBusy(true);
    try {
      await work(botId);
      refreshStates();
    } finally {
      setBusy(false);
      writing.current = false;
    }
  };

  return {
    members,
    states,
    stateError,
    memberError,
    busy,
    pendingCliCodes,
    reload: () => {
      refreshMembers();
      refreshStates();
    },
    setMembership: (setId: string, code: string, present: boolean) =>
      write(async (id) => {
        await service.setMembership(id, setId, code, present, ownerId);
        // 成员列表可能先于交付状态返回，避免把旧的安装记录显示成未分组 CLI。
        if (!present) setStates((current) => current.filter((item) => item.code !== code));
        // 写入成功到成员回读完成之间存在暂态窗口：新加的 CLI 已出现在交付状态里、
        // 却尚未进入任何能力集成员，直接推导未分组交付会把它短暂渲染进
        // 「其他 CLI 交付」再消失（视觉闪烁）。先登记该 code，成员回读完成后清除。
        if (present) setPendingCliCodes((current) => new Set(current).add(code));
        refreshMembers();
      }),
    retry: (code: string) => write((id) => service.retry(id, code, serviceBot, ownerId)),
    updateCallType: (code: string, callType: 'owner' | 'caller') =>
      write(async (id) => {
        const identity = await service.updateCallType(id, code, callType, ownerId);
        setStates((current) => current.map((item) => (item.code === code ? { ...item, identity } : item)));
      }),
  };
}
