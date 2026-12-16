import type { ConversationRef, ConversationTarget, HistoryMessage, OpenSource, RecoveryState, TaskPanelDeclaration, TaskPanelHost } from '../contracts';
import { parseTaskPanelDeclarations } from '../history/parseTaskPanelDeclarations';
import { createTaskClient, mainSessionId, recordTitle, type TaskListRecord } from '../data/taskClient';
import type { TaskNavRecord } from '../panel/v2/taskPanelNav';
import {
  collectHistoryWindowStats,
  filterTaskIdsByRetainedHistory,
  isTaskWithinRetainedWindow,
} from './retainedHistoryFilter';
export interface TaskPanelSnapshot {
  conversation: ConversationRef | null; activeTaskId: string | null; associatedTaskIds: readonly string[]; orderedTaskIds: readonly string[];
  navByTask: Record<string, TaskNavRecord>; recovery: RecoveryState;
  records: readonly TaskListRecord[]; navigationError: string | null;
}
const emptyNav = (): TaskNavRecord => ({ selectedNodeId: null, drillStack: [] });
export function createTaskPanelController(host: TaskPanelHost) {
  let snapshot: TaskPanelSnapshot = { conversation: null, activeTaskId: null, associatedTaskIds: [], orderedTaskIds: [], navByTask: {},
    recovery: { status: 'idle' }, records: [], navigationError: null };
  const listeners = new Set<() => void>();
  const update = (patch: Partial<TaskPanelSnapshot>) => { snapshot = { ...snapshot, ...patch }; listeners.forEach(fn => fn()); };
  const client = createTaskClient(host);
  let epoch = 0; let focus = 0; let viewerId: string | null = null;
  let associationAbort = new AbortController();
  let recoveryAbort = new AbortController(); let navigationAbort = new AbortController();
  let cursor: string | null = null; let pagesRead = 0; let historyDone = false;
  let scanning = false; let disposed = false; let recoveryStarted = false;
  let recoveryPhase: 'association' | 'history' = 'association';
  let navigationTargetSession: string | null = null;
  const cursors = new Set<string>(); const tabs = new Map<string, TaskPanelDeclaration>();
  const origins = new Map<string, { handle: unknown; sessionId: string | null }>();
  const valid = (generation: number, revision: number) => !disposed && generation === epoch && revision === focus && host.getViewer()?.userId === viewerId;
  const declaration = (taskId: string, title = '任务'): TaskPanelDeclaration => ({ id: `task-${taskId}`,
    type: 'taskPanel.TaskLoopView', title, closable: true, defaultWidth: 420,
    params: { taskId, userId: host.getViewer()?.userId, taskApiBase: host.taskApiBase, apiBaseUrl: '', bcsBaseUrl: '' } });
  const openTask = (tab: TaskPanelDeclaration, source: OpenSource, present = true) => {
    if (disposed || !tab.params.taskId.trim()) return;
    const id = tab.params.taskId;
    const alreadyOpen = tabs.has(id);
    if (source === 'explicit' && snapshot.activeTaskId !== id) {
      navigationAbort.abort(); navigationTargetSession = null; host.preservePanel(false);
    }
    if (alreadyOpen && source !== 'explicit') {
      if (present && source === 'recovery') host.present(tab, source);
      return;
    }
    const keepFocus = source === 'recovery' && snapshot.activeTaskId !== null;
    if (!keepFocus) { focus++; recoveryAbort.abort(); }
    if (!origins.has(id)) origins.set(id, origins.get(snapshot.activeTaskId ?? '') ?? { handle: host.captureOrigin(), sessionId: snapshot.conversation?.sessionId ?? host.getConversation()?.sessionId ?? null });
    tabs.set(id, tab);
    update({ activeTaskId: keepFocus ? snapshot.activeTaskId : id, recovery: { status: 'opened' },
      associatedTaskIds: [...new Set([...snapshot.associatedTaskIds, id])],
      orderedTaskIds: [...new Set([...snapshot.orderedTaskIds, id])],
      navByTask: { ...snapshot.navByTask, [id]: snapshot.navByTask[id] ?? emptyNav() } });
    if (present) host.present({ ...tab, params: { ...tab.params, userId: host.getViewer()?.userId } }, source);
  };
  const loadRecords = async (
    generation: number,
    signal = recoveryAbort.signal,
    taskIds?: readonly string[],
  ) => {
    const owner = snapshot.conversation?.sessionId.match(/:(?:user|direct):([^:]+)$/)?.[1] || viewerId;
    if (!owner) return [];
    try {
      const records = await client.list(owner, signal, taskIds);
      if (!disposed && generation === epoch && !signal.aborted) update({ records });
      return records;
    } catch (error) {
      if (signal.aborted) return [];
      throw error;
    }
  };
  const scan = async () => {
    if (scanning || disposed || !snapshot.conversation || snapshot.activeTaskId || !viewerId) return;
    const generation = epoch; const revision = focus; const conversation = snapshot.conversation;
    const signal = recoveryAbort.signal; recoveryPhase = 'history'; scanning = true; update({ recovery: { status: 'searching' } });
    const historyStats = { hasMessages: false, oldestTimestampMs: Number.NaN, declaredTaskIds: new Set<string>() };
    try {
      for (let count = 0; count < 20 && !historyDone; count++) {
        const page = await host.history.readPage(conversation, cursor, signal);
        if (!valid(generation, revision) || signal.aborted) return;
        pagesRead++;
        collectHistoryWindowStats(page.messages, historyStats);
        const found = [...page.messages]
          .sort((a, b) => a.timestamp - b.timestamp)
          .flatMap(message => parseTaskPanelDeclarations(message.content));
        if (found.length) {
          update({ orderedTaskIds: [...new Set(found.map(tab => tab.params.taskId))],
            activeTaskId: snapshot.activeTaskId ?? found[found.length - 1].params.taskId });
          found.forEach((tab) => openTask(tab, 'recovery'));
          return;
        }
        if (page.nextCursor === null) { historyDone = true; break; }
        if (page.nextCursor === cursor || cursors.has(page.nextCursor)) throw new Error('历史分页游标未推进，请重试。');
        cursors.add(page.nextCursor); cursor = page.nextCursor;
      }
      if (!valid(generation, revision) || signal.aborted) return;
      if (!historyDone && cursor !== null) { update({ recovery: { status: 'incomplete', pagesRead, resumeCursor: cursor } }); return; }
      const records = await loadRecords(generation);
      if (!valid(generation, revision) || signal.aborted) return;
      const latest = records
        .filter(r => mainSessionId(r) === conversation.sessionId && isTaskWithinRetainedWindow(r, historyStats))
        .sort((a, b) => Date.parse((b.gmt_modified || b.gmt_create || '').replace(' ', 'T')) - Date.parse((a.gmt_modified || a.gmt_create || '').replace(' ', 'T')))[0];
      if (latest) openTask(declaration(latest.task_id, recordTitle(latest)), 'recovery');
      else update({ recovery: { status: 'not-found' } });
    } catch (error) {
      if (valid(generation, revision) && !signal.aborted) update({ recovery: { status: 'error', reason: error instanceof Error ? error.message : '恢复失败' } });
    } finally { if (generation === epoch) scanning = false; }
  };
  const enterConversation = async (conversation: ConversationRef, presentedTask?: TaskPanelDeclaration | null, options: { recover?: boolean } = {}) => {
    if (disposed) return;
    const sameConversation = snapshot.conversation?.sessionId === conversation.sessionId && viewerId === host.getViewer()?.userId;
    if (sameConversation && (options.recover === false || recoveryStarted)) {
      if (snapshot.navigationError) update({ navigationError: null });
      return;
    }
    const taskHandoff = navigationTargetSession === conversation.sessionId && !navigationAbort.signal.aborted;
    if (taskHandoff) {
      navigationTargetSession = null; recoveryStarted = true;
      update({ conversation, navigationError: null }); return;
    }
    if (!sameConversation) {
      navigationAbort.abort(); navigationTargetSession = null; host.preservePanel(false);
      epoch++; associationAbort.abort(); associationAbort = new AbortController();
      recoveryAbort.abort(); recoveryAbort = new AbortController();
      cursor = null; pagesRead = 0; historyDone = false; scanning = false; cursors.clear(); recoveryStarted = false; recoveryPhase = 'association';
      const nextViewer = host.getViewer()?.userId ?? null;
      tabs.clear();
      if (viewerId !== nextViewer) origins.clear();
      viewerId = nextViewer;
      // External conversation changes get a fresh default selection; task handoffs above preserve explicit navigation.
      update({ conversation, navigationError: null, activeTaskId: null, associatedTaskIds: [], orderedTaskIds: [], navByTask: {}, records: [], recovery: { status: 'idle' } });
    }
    if (!viewerId) return;
    // Scoped SDK presentation is adopted before any lookup, without opening a duplicate tab.
    if (presentedTask && !snapshot.activeTaskId) {
      openTask(presentedTask, 'message', false); recoveryAbort = new AbortController();
    }
    // Route/SDK handoff is independent of when visible chat history becomes ready.
    if (options.recover === false) return;
    recoveryStarted = true; recoveryPhase = 'association';
    if (!snapshot.activeTaskId) update({ recovery: { status: 'searching' } });
    const generation = epoch; const revision = focus;
    try {
      // Association discovery belongs to the conversation, not the current tab's focus.
      const signal = associationAbort.signal;
      const isCurrent = () => !disposed && generation === epoch && !signal.aborted && host.getViewer()?.userId === viewerId;
      const ids = await client.bySession(conversation.sessionId, signal);
      if (!isCurrent()) return;
      if (ids.length) {
        let records: TaskListRecord[] = [];
        try { records = await loadRecords(generation, signal, ids); } catch { /* task id is already authoritative; metadata is supplemental */ }
        if (!isCurrent()) return;
        const botId = conversation.botId?.trim() || null;
        const scopedIds = botId
          ? ids.filter(id => {
            const record = records.find(r => r.task_id === id);
            if (!record?.owner_bot_id) return true;
            return record.owner_bot_id.trim() === botId;
          })
          : ids;
        update({ associatedTaskIds: [...new Set([...scopedIds, ...snapshot.associatedTaskIds])] });
        const created = new Map(records.map(record => [record.task_id, Date.parse((record.gmt_create ?? '').replace(' ', 'T'))]));
        // by_session is newest-first by association update, not task creation.
        // Creation time wins; absent metadata retains the reverse index order.
        const ordered = [...new Set(scopedIds)].reverse().sort((a, b) => {
          const left = created.get(a); const right = created.get(b);
          return Number.isFinite(left) && Number.isFinite(right) ? left! - right! : 0;
        });
        const retainedOrdered = await filterTaskIdsByRetainedHistory(
          host.history,
          conversation,
          ordered,
          records,
          signal,
        );
        if (!isCurrent()) return;
        if (!retainedOrdered.length) {
          update({
            associatedTaskIds: snapshot.associatedTaskIds.filter(id => !ids.includes(id)),
            orderedTaskIds: [...snapshot.orderedTaskIds.filter(id => !ids.includes(id))],
            activeTaskId: snapshot.activeTaskId,
            recovery: snapshot.activeTaskId ? snapshot.recovery : { status: 'not-found' },
          });
          return;
        }
        update({ orderedTaskIds: [...retainedOrdered, ...snapshot.orderedTaskIds.filter(id => !retainedOrdered.includes(id))],
          activeTaskId: snapshot.activeTaskId ?? retainedOrdered[retainedOrdered.length - 1] });
        for (const id of retainedOrdered) {
          const record = records.find(r => r.task_id === id);
          openTask(declaration(id, record ? recordTitle(record) : '任务'), 'recovery');
        }
        return;
      }
    } catch (error) {
      const status = (error as { status?: number })?.status;
      if (status === 401 || status === 403) {
        if (valid(generation, revision)) update({ recovery: { status: 'error', reason: '无权读取该会话的任务，或登录状态已失效。' } });
        return;
      }
      // Missing legacy index is recoverable through authenticated history.
    }
    if (valid(generation, revision)) await scan();
  };
  const navigate = async (taskId: string, target: ConversationTarget | null, restore = false) => {
    if (disposed || (!target && !restore)) return;
    navigationAbort.abort(); const ctrl = new AbortController(); navigationAbort = ctrl;
    const generation = epoch;
    navigationTargetSession = restore ? origins.get(taskId)?.sessionId ?? null : target?.sessionId ?? null;
    update({ navigationError: null }); host.preservePanel(true);
    let ready = false;
    try {
      const outcome = restore ? await host.restoreOrigin(origins.get(taskId)?.handle, ctrl.signal) : await host.navigate(target!, ctrl.signal);
      ready = outcome.status === 'ready';
      if (!ctrl.signal.aborted && generation === epoch && outcome.status !== 'ready' && outcome.status !== 'cancelled') update({ navigationError: outcome.reason });
    } catch (error) {
      if (!ctrl.signal.aborted && generation === epoch && !(error instanceof Error && error.name === 'AbortError')) update({ navigationError: error instanceof Error ? error.message : '会话跳转失败' });
    } finally { if (!disposed && navigationAbort === ctrl) {
      if (!ready || snapshot.conversation?.sessionId === navigationTargetSession) navigationTargetSession = null;
      host.preservePanel(false);
    } }
  };
  const cancelNavigation = () => { if (disposed) return; navigationAbort.abort(); navigationTargetSession = null; host.preservePanel(false); };
  // Browsing/navigation is local UI state, not a Bot instruction. Some SDK hosts
  // immediately send interaction descriptions, so do not emit interactions here.
  const changeNav = (taskId: string, fn: (nav: TaskNavRecord) => TaskNavRecord) => { if (disposed) return; update({
    navByTask: { ...snapshot.navByTask, [taskId]: fn(snapshot.navByTask[taskId] ?? emptyNav()) },
  }); };
  const controller = {
    host, getSnapshot: () => snapshot,
    subscribe: (listener: () => void) => { if (disposed) return () => {}; listeners.add(listener); return () => { listeners.delete(listener); }; },
    enterConversation, openTask, cancelNavigation,
    // The SDK has already mounted this declaration; adopt focus without opening a second tab.
    adoptPresentedTask(tab: TaskPanelDeclaration) {
      if (snapshot.activeTaskId !== tab.params.taskId) openTask(tab, 'explicit', false);
    },
    closeTask(taskId?: string) {
      if (disposed) return;
      const id = taskId ?? snapshot.activeTaskId;
      if (id) {
        tabs.delete(id);
        origins.delete(id);
      }
      if (id && snapshot.activeTaskId !== id) return;
      focus++; recoveryAbort.abort(); navigationAbort.abort(); navigationTargetSession = null; host.preservePanel(false);
      const associatedTaskIds = snapshot.associatedTaskIds.filter((value) => value !== id);
      const navByTask = { ...snapshot.navByTask };
      if (id) delete navByTask[id];
      update({ navigationError: null, activeTaskId: null, associatedTaskIds, orderedTaskIds: snapshot.orderedTaskIds.filter(value => value !== id), navByTask, recovery: { status: 'idle' } });
    },
    continueRecovery: async () => {
      if (disposed) return;
      if (snapshot.recovery.status === 'error' && recoveryPhase === 'association' && snapshot.conversation) {
        recoveryStarted = false;
        await enterConversation(snapshot.conversation); return;
      }
      if (recoveryAbort.signal.aborted) recoveryAbort = new AbortController();
      await scan();
    },
    ingestMessages(messages: readonly HistoryMessage[]) {
      const tabsInMessages = [...messages]
        .sort((a, b) => a.timestamp - b.timestamp)
        .flatMap((message) => parseTaskPanelDeclarations(message.content));
      tabsInMessages.forEach((tab) => openTask(tab, 'message'));
    },
    nav(taskId: string) {
      const record = snapshot.navByTask[taskId] ?? emptyNav();
      return { ...record,
        selectDefaultNode: (id: string) => changeNav(taskId, r => ({ ...r, selectedNodeId: id })),
        selectRootNode: (id: string) => { changeNav(taskId, r => ({ ...r, selectedNodeId: id })); void navigate(taskId, null, origins.has(taskId)); },
        selectNode: (id: string, target: ConversationTarget | null) => { changeNav(taskId, r => ({ ...r, selectedNodeId: id })); void navigate(taskId, target); },
        drillInto: (id: string, target: ConversationTarget | null) => { changeNav(taskId, r => ({ ...r, drillStack: r.drillStack.includes(id) || r.drillStack.length >= 2 ? r.drillStack : [...r.drillStack, id] })); void navigate(taskId, target); },
        backToOverview: () => { changeNav(taskId, r => ({ ...r, drillStack: [] })); },
      };
    },
    leaveConversation() {
      if (disposed) return;
      recoveryStarted = false; epoch++; focus++; associationAbort.abort(); recoveryAbort.abort(); navigationAbort.abort(); navigationTargetSession = null; host.preservePanel(false);
      update({ conversation: null, navigationError: null, activeTaskId: null, associatedTaskIds: [], orderedTaskIds: [], records: [], recovery: { status: 'idle' } });
    },
    dispose() { if (disposed) return; controller.leaveConversation(); disposed = true; listeners.clear(); tabs.clear(); origins.clear(); },
  };
  return controller;
}
export type TaskPanelController = ReturnType<typeof createTaskPanelController>;
