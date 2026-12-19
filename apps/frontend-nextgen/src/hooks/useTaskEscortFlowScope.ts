import type { TaskEscortWorkflowItem, TaskEscortWorkflowSpec } from '@/components/BotWorkshop/TaskEscort/types';
import { resolveTaskEscortWorkflowBotRef, taskEscortService } from '@/services/taskEscort';
import { type ExternalAuthState, useExternalAuthStore } from '@/stores/externalAuthStore';
import { useIdentityStore } from '@/stores/identityStore';
import { useCallback, useLayoutEffect, useRef, useState } from 'react';

type AuthScope = Pick<ExternalAuthState, 'status' | 'authEpoch'>;

interface Selection {
  token: symbol;
  workflowId: string;
  spec: TaskEscortWorkflowSpec | null;
  dirty: boolean;
  loading: boolean;
  saving: boolean;
}

interface FlowView {
  workflows: TaskEscortWorkflowItem[] | null;
  selection: Selection | null;
  isLoadingList: boolean;
  isCreatingWorkflow: boolean;
  error: string | null;
}

interface SelectionToRestore {
  workflowId: string;
  draft: TaskEscortWorkflowSpec | null;
}

interface Session extends AuthScope {
  generation: number;
  editorScope: string;
  botRef: string;
  humanId: string | undefined;
  request: AbortController | null;
  restoring: SelectionToRestore | null;
  view: FlowView;
}

const emptyView: FlowView = {
  workflows: null,
  selection: null,
  isLoadingList: false,
  isCreatingWorkflow: false,
  error: null,
};

function authUnavailable(status: AuthScope['status']) {
  // ACE gateway does not populate external OAuth status. Unknown is not proof of access;
  // only the executable-workflows endpoint can authorize the rows.
  return status === 'unauthenticated' || status === 'error';
}

export function useTaskEscortFlowScope(
  botId: string | undefined,
  bindingOwnerId: string | undefined,
  enabled: boolean,
  editorScope: string,
) {
  const botRef = resolveTaskEscortWorkflowBotRef(botId, bindingOwnerId);
  const status = useExternalAuthStore((state) => state.status);
  const authEpoch = useExternalAuthStore((state) => state.authEpoch);
  const humanId = useIdentityStore((state) => state.currentIdentityId);
  const active = useRef<Session | null>(null);
  const generation = useRef(0);
  const [snapshot, setSnapshot] = useState<{ session: Session; view: FlowView } | null>(null);

  const publish = useCallback((session: Session, patch: Partial<FlowView>) => {
    if (active.current !== session) return;
    session.view = { ...session.view, ...patch };
    setSnapshot({ session, view: session.view });
  }, []);

  const loadSelection = useCallback(
    async (session: Session, workflowId: string, draft: TaskEscortWorkflowSpec | null = null) => {
      if (active.current !== session || !session.view.workflows?.some((row) => row.workflowId === workflowId)) return;
      const selection = { token: Symbol(), workflowId, spec: null, dirty: false, loading: true, saving: false };
      publish(session, { selection, error: null });
      try {
        const spec = (await taskEscortService.getWorkflow(workflowId)) as TaskEscortWorkflowSpec;
        if (spec.id !== workflowId) throw new Error('工作流定义与所选工作流不匹配');
        if (session.view.selection?.token !== selection.token) return;
        publish(session, { selection: { ...selection, spec: draft ?? spec, dirty: !!draft, loading: false } });
      } catch (cause: unknown) {
        if (session.view.selection?.token !== selection.token) return;
        const error = cause instanceof Error ? cause.message : '加载工作流定义失败';
        publish(session, { selection: null, error });
      }
    },
    [publish],
  );

  const loadList = useCallback(
    async (session: Session, created?: TaskEscortWorkflowSpec) => {
      session.request?.abort();
      if (active.current !== session) return;
      const request = new AbortController();
      session.request = request;
      const restore = session.restoring;
      publish(session, { workflows: null, selection: null, error: null, isLoadingList: true });
      try {
        const workflows = await taskEscortService.listExecutableWorkflowsForBot(session.botRef, request.signal);
        if (request.signal.aborted) return;
        const selection =
          created && workflows.some((row) => row.workflowId === created.id)
            ? { token: Symbol(), workflowId: created.id, spec: created, dirty: false, loading: false, saving: false }
            : null;
        publish(session, { workflows, selection, isLoadingList: false });
        // Do not show a cached draft until both discovery and the detail read reauthorize it.
        if (restore) await loadSelection(session, restore.workflowId, restore.draft);
      } catch (cause: unknown) {
        if (request.signal.aborted) return;
        const error = cause instanceof Error ? cause.message : '加载工作流列表失败';
        publish(session, { error, isLoadingList: false });
      } finally {
        if (session.request === request) session.restoring = null;
      }
    },
    [loadSelection, publish],
  );

  useLayoutEffect(() => {
    if (!enabled || !botRef) {
      setSnapshot(null);
      return;
    }

    function invalidate() {
      const session = active.current;
      active.current = null;
      session?.request?.abort();
    }

    function start(exactBotRef: string) {
      invalidate();
      const auth = useExternalAuthStore.getState();
      if (authUnavailable(auth.status)) {
        setSnapshot(null);
        return;
      }
      const session: Session = {
        generation: ++generation.current,
        editorScope,
        botRef: exactBotRef,
        humanId: useIdentityStore.getState().currentIdentityId,
        status: auth.status,
        authEpoch: auth.authEpoch,
        request: null,
        restoring: null,
        view: emptyView,
      };
      active.current = session;
      void loadList(session);
    }

    // Invalidate on every transition, even if React batches a loss and recovery into one render.
    const unsubscribeAuth = useExternalAuthStore.subscribe((next, previous) => {
      if (next.status !== previous.status || next.authEpoch !== previous.authEpoch) start(botRef);
    });
    // Bot Workshop's human identity can change independently in ACE. This is only a local fence.
    const unsubscribeIdentity = useIdentityStore.subscribe((next, previous) => {
      if (next.currentIdentityId !== previous.currentIdentityId) start(botRef);
    });
    start(botRef);
    return () => {
      unsubscribeAuth();
      unsubscribeIdentity();
      invalidate();
    };
  }, [botRef, editorScope, enabled, loadList]);

  // Hide old data in the render itself, before the effect can commit the new scope.
  const session =
    enabled &&
    snapshot?.session.botRef === botRef &&
    snapshot.session.editorScope === editorScope &&
    snapshot.session.humanId === humanId &&
    snapshot.session.status === status &&
    snapshot.session.authEpoch === authEpoch
      ? snapshot.session
      : null;
  const view = session && snapshot ? snapshot.view : emptyView;

  const refreshList = useCallback(async () => {
    if (!session || active.current !== session || session.view.isCreatingWorkflow || session.view.selection?.saving)
      return;
    const selection = session.view.selection;
    if (selection && selection.workflowId !== session.restoring?.workflowId) {
      session.restoring = { workflowId: selection.workflowId, draft: selection.dirty ? selection.spec : null };
    }
    await loadList(session);
  }, [loadList, session]);

  const selectWorkflow = useCallback(
    (workflowId: string) => {
      if (!session || active.current !== session || session.view.isCreatingWorkflow || session.view.selection?.saving)
        return;
      if (!session.view.workflows?.some((row) => row.workflowId === workflowId)) return;
      session.restoring = null;
      void loadSelection(session, workflowId);
    },
    [loadSelection, session],
  );

  const scopeError = !enabled
    ? null
    : !botRef
    ? '无法确认 Bot 的绑定身份'
    : authUnavailable(status)
    ? '无法确认登录权限，请登录后重试'
    : null;

  return { active, session, view, scopeError, loadList, publish, refreshList, selectWorkflow };
}
