import {
  collaborationCandidateService,
  type CollaborationBotView,
} from '@/services/workspace/collaborationCandidateService';
import type { MutableRefObject } from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { CandidateFilterMode, CandidateTab } from './useGroupCollaborationPicker.types';

const PAGE_SIZE = 50;
const SEARCH_DEBOUNCE_MS = 350;

const appendUnique = (current: CollaborationBotView[], incoming: CollaborationBotView[]) => [
  ...current,
  ...incoming.filter((bot) => !current.some((item) => item.id === bot.id)),
];

export interface PickerListsController {
  friends: CollaborationBotView[];
  mine: CollaborationBotView[];
  candidates: CollaborationBotView[];
  isLoadingFriends: boolean;
  isLoadingMine: boolean;
  isLoadingCandidates: boolean;
  isLoadingMore: boolean;
  friendsHasMore: boolean;
  mineHasMore: boolean;
  candidatesHasMore: boolean;
  error?: string;
  retry: () => void;
  loadMore: () => void;
  /** 当前已加载的可协作列表，供 discover 补充历史元数据（不作为过滤条件）。 */
  candidatesRef: MutableRefObject<CollaborationBotView[]>;
}

interface UsePickerListsInput {
  enabled: boolean;
  actorId: string | null | undefined;
  showMineTab: boolean;
  tab: CandidateTab;
  filterMode: CandidateFilterMode;
  search: string;
}

/**
 * 发起协作弹窗的列表数据层：好友/已管理/可协作三列表的首屏加载、防抖搜索与上拉分页。
 * 状态自持，Picker 与推荐链路只消费 Controller。
 */
export function usePickerLists(input: UsePickerListsInput): PickerListsController {
  const { enabled, actorId, showMineTab, tab, filterMode, search } = input;
  const [friends, setFriends] = useState<CollaborationBotView[]>([]);
  const [mine, setMine] = useState<CollaborationBotView[]>([]);
  const [candidates, setCandidates] = useState<CollaborationBotView[]>([]);
  const [isLoadingFriends, setIsLoadingFriends] = useState(false);
  const [isLoadingMine, setIsLoadingMine] = useState(false);
  const [isLoadingCandidates, setIsLoadingCandidates] = useState(false);
  const [isLoadingMoreFriends, setIsLoadingMoreFriends] = useState(false);
  const [isLoadingMoreOthers, setIsLoadingMoreOthers] = useState(false);
  const isLoadingMore = tab === 'friends' ? isLoadingMoreFriends : isLoadingMoreOthers;
  const [friendsHasMore, setFriendsHasMore] = useState(false);
  const [mineHasMore, setMineHasMore] = useState(false);
  const [candidatesHasMore, setCandidatesHasMore] = useState(false);
  const [friendsError, setFriendsError] = useState<string>();
  const [otherError, setOtherError] = useState<string>();
  const error = tab === 'friends' ? friendsError : otherError;
  const [friendsRetryNonce, setFriendsRetryNonce] = useState(0);
  const [retryNonce, setRetryNonce] = useState(0);
  const friendsSeenRef = useRef<string | null>(null);
  const friendsOffsetRef = useRef(0);
  const pendingFriendPageRef = useRef<Promise<unknown> | null>(null);
  const mineOffsetRef = useRef(0);
  const candidatesOffsetRef = useRef(0);
  // ref 提供当前已加载候选的最新元数据，不限制 discover 结果。
  const candidatesRef = useRef<CollaborationBotView[]>([]);

  useEffect(() => {
    candidatesRef.current = candidates;
  }, [candidates]);

  // 好友列表在弹窗打开后按 actor 拉取第一页；关闭再打开同一 actor 时不重复请求。
  useEffect(() => {
    // 关闭弹窗、切换身份或重试后，旧分页响应不能改写新列表或结束新请求的加载状态。
    if (pendingFriendPageRef.current) {
      pendingFriendPageRef.current = null;
      setIsLoadingMoreFriends(false);
    }
    if (actorId && friendsSeenRef.current === actorId) return;
    // 身份切换后立即丢弃旧页，即使新身份未就绪或首屏请求失败。
    friendsSeenRef.current = null;
    friendsOffsetRef.current = 0;
    setFriends([]);
    setFriendsHasMore(false);
    setFriendsError(undefined);
    if (!enabled || !actorId || actorId === 'me') {
      setIsLoadingFriends(false);
      return;
    }

    let cancelled = false;
    setIsLoadingFriends(true);
    void collaborationCandidateService
      .listFriends(actorId, { offset: 0, limit: PAGE_SIZE, detailSource: 'collaboration' })
      .then((res) => {
        if (cancelled) return;
        friendsSeenRef.current = actorId;
        setIsLoadingFriends(false);
        if (res.ok) {
          setFriends(res.data.items);
          setFriendsHasMore(res.data.hasMore);
          friendsOffsetRef.current = res.data.offset;
        } else {
          setFriendsError(res.error.friendlyMessage);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [actorId, enabled, friendsRetryNonce]);

  // 用户身份可查看已管理的 Bot；切到「已管理 Bot」Tab 时拉取第一页并本地搜索。
  useEffect(() => {
    if (!enabled || !showMineTab || tab !== 'mine') return;
    let cancelled = false;
    setIsLoadingMine(true);
    setOtherError(undefined);
    void collaborationCandidateService.listMine({ offset: 0, limit: PAGE_SIZE }).then((res) => {
      if (cancelled) return;
      setIsLoadingMine(false);
      if (res.ok) {
        setMine(res.data.items);
        setMineHasMore(res.data.hasMore);
        mineOffsetRef.current = res.data.offset;
      } else {
        setOtherError(res.error.friendlyMessage);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [enabled, retryNonce, showMineTab, tab]);

  // 可协作 Bot 在切到对应 tab 时加载第一页；搜索词变更做防抖并回退到第一页。
  useEffect(() => {
    if (!enabled || !actorId || actorId === 'me' || tab !== 'candidates' || filterMode === 'profile') return;
    let cancelled = false;
    setIsLoadingCandidates(true);
    setOtherError(undefined);
    const timer = window.setTimeout(() => {
      void collaborationCandidateService
        .listCandidates(actorId, { name: search.trim() || undefined, offset: 0, limit: PAGE_SIZE })
        .then((res) => {
          if (cancelled) return;
          setIsLoadingCandidates(false);
          if (res.ok) {
            setCandidates(res.data.items);
            setCandidatesHasMore(res.data.hasMore);
            candidatesOffsetRef.current = res.data.offset;
          } else {
            setOtherError(res.error.friendlyMessage);
          }
        });
    }, SEARCH_DEBOUNCE_MS);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      setIsLoadingCandidates(false);
    };
  }, [actorId, enabled, filterMode, retryNonce, search, tab]);

  const loadNextPage = useCallback(() => {
    if (!enabled || !actorId || actorId === 'me' || isLoadingMore) return;
    // 画像推荐结果不分页，保持推荐结果与原列表数据隔离。
    if (tab === 'candidates' && filterMode === 'profile' && search.trim()) return;
    const loadingFriends = tab === 'friends';
    const loadingMine = tab === 'mine';
    const loadingCandidates = tab === 'candidates';
    if (!loadingFriends && !loadingMine && !loadingCandidates) return;
    const hasMore = loadingFriends ? friendsHasMore : loadingMine ? mineHasMore : candidatesHasMore;
    const initialLoading = loadingFriends ? isLoadingFriends : loadingMine ? isLoadingMine : isLoadingCandidates;
    if (!hasMore || initialLoading) return;
    if (loadingFriends && pendingFriendPageRef.current) return;

    // 好友翻页可以在切换 Tab 后完成，加载状态和错误只属于原列表。
    const setIsLoadingMore = loadingFriends ? setIsLoadingMoreFriends : setIsLoadingMoreOthers;
    const setError = loadingFriends ? setFriendsError : setOtherError;
    setIsLoadingMore(true);
    const nextOffset =
      (loadingFriends ? friendsOffsetRef.current : loadingMine ? mineOffsetRef.current : candidatesOffsetRef.current) +
      PAGE_SIZE;
    const request = loadingFriends
      ? collaborationCandidateService.listFriends(actorId, {
          offset: nextOffset,
          limit: PAGE_SIZE,
          detailSource: 'collaboration',
        })
      : loadingMine
      ? collaborationCandidateService.listMine({ offset: nextOffset, limit: PAGE_SIZE })
      : collaborationCandidateService.listCandidates(actorId, {
          name: search.trim() || undefined,
          offset: nextOffset,
          limit: PAGE_SIZE,
        });

    if (loadingFriends) pendingFriendPageRef.current = request;
    void request.then((res) => {
      if (loadingFriends) {
        if (pendingFriendPageRef.current !== request) return;
        pendingFriendPageRef.current = null;
      }
      setIsLoadingMore(false);
      if (!res.ok) {
        setError(res.error.friendlyMessage);
        return;
      }
      if (loadingFriends) {
        setFriends((current) => appendUnique(current, res.data.items));
        setFriendsHasMore(res.data.hasMore);
        friendsOffsetRef.current = res.data.offset;
      } else if (loadingMine) {
        setMine((current) => appendUnique(current, res.data.items));
        setMineHasMore(res.data.hasMore);
        mineOffsetRef.current = res.data.offset;
      } else {
        setCandidates((current) => appendUnique(current, res.data.items));
        setCandidatesHasMore(res.data.hasMore);
        candidatesOffsetRef.current = res.data.offset;
      }
    });
  }, [
    actorId,
    candidatesHasMore,
    enabled,
    filterMode,
    friendsHasMore,
    isLoadingCandidates,
    isLoadingFriends,
    isLoadingMine,
    isLoadingMore,
    mineHasMore,
    search,
    tab,
  ]);

  const loadMore = useCallback(() => {
    if (!error) loadNextPage();
  }, [error, loadNextPage]);

  const retry = useCallback(() => {
    if (tab === 'friends') {
      setFriendsError(undefined);
      // 追加失败时偏移量仍指向上一页，保留该页的已选成员并重试原请求。
      if (friendsHasMore) {
        loadNextPage();
      } else {
        friendsSeenRef.current = null;
        setFriendsRetryNonce((current) => current + 1);
      }
      return;
    }
    setOtherError(undefined);
    setRetryNonce((current) => current + 1);
  }, [friendsHasMore, loadNextPage, tab]);

  return {
    friends,
    mine,
    candidates,
    isLoadingFriends,
    isLoadingMine,
    isLoadingCandidates,
    isLoadingMore,
    friendsHasMore,
    mineHasMore,
    candidatesHasMore,
    error,
    retry,
    loadMore,
    candidatesRef,
  };
}
