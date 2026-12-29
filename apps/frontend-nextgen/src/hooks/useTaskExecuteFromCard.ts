/**
 * useTaskExecuteFromCard —— 卡片「执行」按钮拦截入口。
 *
 * 卡片 task_ready 点「确认」→ aixBridge.submit('执行任务', {__taskAction:'execute', task})
 * → chatBridge.ts 拦截层调本 hook 注入的 setTaskExecuteHandler(task)
 * → 任务 JSON → TaskComposerForm → 大促 OKR 前置判断 Mock（本地 assistant 回复）→ executeTaskService（补 taskComposerContext）
 * → 成功拿 task_id → submitPanelMessage 发 <AixUI type="panel" component="taskPanel.TaskLoopView"> 给 bot
 * → 本地插入 user 消息（SDK 自动）→ MarkdownRender 解析 → 副屏弹出
 * → 消息发后端落库 → loadHistory 拉回 → 副屏持久（切会话/刷新可恢复）。
 */
import type {
  TaskCardHiddenFlags,
  TaskComposerContext,
  TaskComposerForm,
} from '@/services/tasks/taskMapper';
import { buildTaskLaunchMessage, buildTaskPanelAixUI } from '@/services/tasks/taskPanelMessage';
import { runTaskPreflightMock } from '@/services/tasks/taskPreflightMock';
import { executeTaskService } from '@/services/tasks/taskService';
import { setTaskExecuteHandler } from '@/services/workspace/chatBridge';
import type { PanelHandle } from '@tc-chat/core';
import { useEffect, useRef } from 'react';
import { toast } from 'sonner';

/**
 * 任务澄清/已就绪卡片不带 title 字段；按 task-loop 协议 §4.3.1，
 * `task_spec.context.title` 缺失时由平台层从 `task.goal` 派生「短摘要」。
 * 启发式：取首个分句（按换行 / 句末标点 / 中英逗号切），封顶 ≤20 字，超长截 19 字 +「…」。
 * 纯函数，便于单测；空 goal 兜底「任务执行」。
 */
export function deriveTaskTitle(goal: string | undefined | null): string {
  const raw = (goal ?? '').trim();
  if (!raw) return '任务执行';
  const firstClause = raw.split(/[\r\n,，。；;！!？?]/)[0].trim();
  const base = firstClause || raw;
  if (base.length <= 20) return base;
  return base.slice(0, 19) + '…';
}

/** task_ready 卡片传出的 task JSON（dataSource.task）结构。 */
interface TaskReadyTask {
  task_type?: 'dynamic' | 'workflow';
  title?: string;
  background?: string;
  goal?: string;
  deliverables?: string[];
  acceptance_criteria?: string[];
  constraints?: string[];
  resources?: string[];
  workflow_id?: string;
  hidden_flags?: TaskCardHiddenFlags;
}

export interface UseTaskExecuteFromCardOptions {
  panelRef: React.RefObject<PanelHandle | null>;
  context: TaskComposerContext | null;
  /** 按当前会话直发副屏 <AixUI> 消息（绕开全局桥 last-wins）。由各 pane 注入。 */
  submitPanelMessage: (content: string) => void;
  /** relay 首棒必须触发指定 holder 回复；群聊实现需定向到 driver/manager，不能使用静默注入。 */
  submitTaskExecutionMessage?: (content: string, holderId: string) => void;
  /** 演示用：本地追加 assistant 回复，不通过聊天网络请求。 */
  appendAssistantMessage?: (content: string) => void;
  /** 演示用：以流式方式追加 assistant 回复，不通过聊天网络请求。 */
  streamAssistantMessage?: (content: string) => Promise<void>;
  /** 任务 tab 开屏带出的恢复宽（SDK 中 tab defaultWidth 优先于容器级拖宽,拖宽记忆
   *  须经此注入才能在带 defaultWidth 的 tab 上生效）；缺省回落 workspace 记忆键口径。 */
  resolveTaskTabDefaultWidth?: () => number;
}

export function useTaskExecuteFromCard({
  context,
  submitPanelMessage,
  submitTaskExecutionMessage,
  appendAssistantMessage,
  streamAssistantMessage,
  resolveTaskTabDefaultWidth,
}: UseTaskExecuteFromCardOptions): void {
  const inFlightRef = useRef(false);

  useEffect(() => {
    const handler = (taskRaw: Record<string, unknown>) => {
      if (inFlightRef.current) return;
      inFlightRef.current = true;
      const task = taskRaw as TaskReadyTask;
      if (!context) {
        toast.info('当前无可用会话，无法执行任务');
        inFlightRef.current = false;
        return;
      }
      void (async () => {
        try {
          // task JSON → TaskComposerForm
          const form: TaskComposerForm = {
            title: task.title?.trim() || deriveTaskTitle(task.goal),
            objective: task.goal ?? '',
            instruction: [
              task.goal ? `目标：${task.goal}` : '',
              task.deliverables?.length ? `交付物：${task.deliverables.join('；')}` : '',
              task.acceptance_criteria?.length ? `验收标准：${task.acceptance_criteria.join('；')}` : '',
              task.constraints?.length ? `约束：${task.constraints.join('；')}` : '',
            ]
              .filter(Boolean)
              .join('\n'),
            acceptances: task.acceptance_criteria ?? [],
            deliverables: task.deliverables ?? [],
            constraints: task.constraints ?? [],
            resources: task.resources ?? [],
            hidden_flags: task.hidden_flags,
            taskType: task.task_type === 'workflow' ? 'workflow' : 'dynamic',
            workflowId: task.workflow_id,
            background: task.background ?? '',
          };
          // 演示用：命中大促 OKR 时，本地模拟当前 Bot 的需求分析和委派回复。
          // 不发送隐藏指令，不请求专家 Bot；回复完成后仍使用原 context 调用真实 execute。
          const preflight = await runTaskPreflightMock(form);
          if (preflight.matched) {
            if (streamAssistantMessage) {
              await streamAssistantMessage(preflight.message);
            } else {
              appendAssistantMessage?.(preflight.message);
            }
            // 演示脚本：Bot 回复完成后停留 3 秒，再启动真实任务执行。
            await new Promise<void>((resolve) => {
              window.setTimeout(resolve, 3_000);
            });
          }

          const record = await executeTaskService({ form, ctx: context });
          // 发 <AixUI> 副屏消息给 bot：走正常对话链路（插 user 消息 + 发后端落库）。
          // SDK MarkdownRender 解析 user 消息中的 <AixUI type="panel"> → 副屏弹出。
          // 消息落库 → loadHistory 拉回 → 副屏持久（切会话/刷新可恢复）。
          const panelMessage = buildTaskPanelAixUI(record.task_id, form.title, {
            taskId: record.task_id,
            apiBaseUrl: '',
            bcsBaseUrl: '',
            userId: context.ownerUserId,
            // dashboard 图 DTO 不一定带任务列表中的元信息，先把创建时的可用字段
            // 作为副屏 fallback 透传，轮询到完整字段后由 dashboard 值覆盖。
            taskInfoFallback: {
              taskTypeLabel: form.taskType === 'workflow' ? '工作流任务' : '动态任务',
              sourceLabel: context.sourceType === 'coop_group' ? '协作群' : 'Bot 会话',
              ownerBotName: context.ownerBotId,
              createdAt: record.create_time,
              finishedAt: record.finish_time,
            },
          }, resolveTaskTabDefaultWidth?.());
          const launchMessage = buildTaskLaunchMessage(panelMessage, record);
          if (launchMessage.shouldTriggerBot) {
            (submitTaskExecutionMessage ?? submitPanelMessage)(launchMessage.content, context.ownerBotId);
          } else {
            submitPanelMessage(launchMessage.content);
          }
        } catch (err) {
          const msg = err instanceof Error ? err.message : '任务提交失败';
          toast.error(msg);
        } finally {
          inFlightRef.current = false;
        }
      })();
    };
    setTaskExecuteHandler(handler);
    return () => setTaskExecuteHandler(null);
  }, [appendAssistantMessage, context, resolveTaskTabDefaultWidth, streamAssistantMessage, submitPanelMessage, submitTaskExecutionMessage]);
}
