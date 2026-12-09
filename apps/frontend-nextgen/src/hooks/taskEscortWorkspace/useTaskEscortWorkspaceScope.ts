import { useBotWorkshopRequestIdentity } from '@/hooks/useBotWorkshopEditorIdentity';
import { initSpaceContext, refreshSpaceContext, useSpaceContext } from '@/hooks/useSpaceContext';
import { identityService } from '@/services/workspace/identityService';
import { applyIdentityLoadResult } from '@/services/workspace/identityStore';
import { useCallback, useEffect, useRef, useState } from 'react';

/** Human identity isolates UI memory; only the verified host principal authorizes workflow discovery. */
export function useTaskEscortWorkspaceScope() {
  const identity = useBotWorkshopRequestIdentity();
  const space = useSpaceContext((state) => state);
  const currentId = space.currentSpace?.spaceId;
  // The shared space store currently uses numbers. Never send a rounded, unsafe ID to the exact-string API.
  const spaceId =
    typeof currentId === 'number' &&
    Number.isSafeInteger(currentId) &&
    currentId > 0 &&
    currentId === space.currentSpaceId
      ? String(currentId)
      : undefined;
  const [retrying, setRetrying] = useState(false);
  const [failure, setFailure] = useState<{ userId?: string; message: string }>();
  const retryError = failure?.userId === identity.userId ? failure?.message : undefined;
  const mounted = useRef(true);
  const inFlight = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    if (!identity.ready || space.initialized || space.error) return;
    let active = true;
    void initSpaceContext().catch((error: unknown) => {
      if (active)
        setFailure({ userId: identity.userId, message: error instanceof Error ? error.message : '当前空间加载失败' });
    });
    return () => {
      active = false;
    };
  }, [identity.ready, identity.userId, space.initialized, space.error]);
  const retry = useCallback(() => {
    if (inFlight.current) return;
    inFlight.current = true;
    setRetrying(true);
    setFailure(undefined);
    void (async () => {
      try {
        if (!identity.ready) {
          const result = await identityService.loadIdentities();
          if (!mounted.current) return;
          if (result.ok) applyIdentityLoadResult(result.data);
          else setFailure({ userId: identity.userId, message: result.error.friendlyMessage });
        } else {
          await (space.initialized ? refreshSpaceContext() : initSpaceContext());
        }
      } catch (error: unknown) {
        if (mounted.current)
          setFailure({
            userId: identity.userId,
            message: error instanceof Error ? error.message : '当前身份或空间加载失败',
          });
      } finally {
        inFlight.current = false;
        if (mounted.current) setRetrying(false);
      }
    })();
  }, [identity.ready, identity.userId, space.initialized]);
  const spaceError =
    retryError ?? space.error ?? (space.initialized && !spaceId ? '未获取到有效的当前空间' : undefined);
  return {
    ...identity,
    spaceId,
    ready: identity.ready && space.initialized && !!spaceId && !spaceError && !retrying,
    loading: identity.loading || retrying || (identity.ready && !spaceError && (!space.initialized || space.loading)),
    error: identity.ready ? spaceError : retryError ?? identity.error,
    key: `${identity.userId ?? 'unresolved'}:${spaceId ?? 'unresolved'}`,
    retry,
  };
}
