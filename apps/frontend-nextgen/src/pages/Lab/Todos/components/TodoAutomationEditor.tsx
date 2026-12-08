import { Button } from '@/components/ui/Button';
import { Checkbox } from '@/components/ui/Checkbox';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Textarea } from '@/components/ui/Textarea';
import { TodoAutomationScheduleFields, type TodoAutomationScheduleMode } from './TodoAutomationScheduleFields';
import type { TodoAutoImportRule, TodoBotOption, TodoExecutorOption, TodoSourceProject } from '@/domain/todos/models';
import { DEFAULT_ROUTINE_CRON, isRoutineSchedulePreset } from '@/services/botWorkshop/routineSchedule';
import { useEffect, useState } from 'react';


interface TodoAutomationEditorProps {
  open: boolean;
  rule?: TodoAutoImportRule;
  projects: TodoSourceProject[];
  projectsLoading: boolean;
  executorOptions: TodoExecutorOption[];
  schedulerBots: TodoBotOption[];
  saving: boolean;
  onOpenChange: (open: boolean) => void;
  onSave: (input: {
    name: string;
    sourceContainerIds: string[];
    filterText: string;
    botId: string;
    schedulerBotId: string;
    triggerIntervalSeconds: number;
    scheduleType: 'interval' | 'cron';
    cronExpression: string;
    timeoutSecs: number;
  }) => Promise<boolean>;
}

const DEFAULT_TRIGGER_INTERVAL_SECONDS = 1800;
const DEFAULT_TIMEOUT_SECONDS = 1800;

export function TodoAutomationEditor({
  open,
  rule,
  projects,
  projectsLoading,
  executorOptions,
  schedulerBots,
  saving,
  onOpenChange,
  onSave,
}: TodoAutomationEditorProps) {
  const [containerIds, setContainerIds] = useState<string[]>([]);
  const [name, setName] = useState('');
  const [filterText, setFilterText] = useState('');
  const [botId, setBotId] = useState('');
  const [schedulerBotId, setSchedulerBotId] = useState('');
  const [scheduleMode, setScheduleMode] = useState<TodoAutomationScheduleMode>('preset');
  const [cronExpression, setCronExpression] = useState<string>(DEFAULT_ROUTINE_CRON);
  const [triggerIntervalSeconds, setTriggerIntervalSeconds] = useState(
    String(DEFAULT_TRIGGER_INTERVAL_SECONDS),
  );
  const [timeoutSecs, setTimeoutSecs] = useState(String(DEFAULT_TIMEOUT_SECONDS));

  useEffect(() => {
    if (!open) return;
    setContainerIds(rule?.sourceContainerIds ?? []);
    setName(rule?.name ?? '');
    setFilterText(rule?.filterText ?? '');
    setBotId(rule?.botId ?? executorOptions[0]?.id ?? '');
    setSchedulerBotId(rule?.schedulerBotId ?? schedulerBots[0]?.botId ?? '');
    const nextCron = rule?.cronExpression ?? DEFAULT_ROUTINE_CRON;
    setScheduleMode(
      rule?.scheduleType === 'interval'
        ? 'interval'
        : isRoutineSchedulePreset(nextCron)
        ? 'preset'
        : 'custom',
    );
    setCronExpression(rule?.cronExpression ?? DEFAULT_ROUTINE_CRON);
    setTriggerIntervalSeconds(String(rule?.triggerIntervalSeconds ?? DEFAULT_TRIGGER_INTERVAL_SECONDS));
    setTimeoutSecs(String(rule?.timeoutSecs ?? DEFAULT_TIMEOUT_SECONDS));
  }, [executorOptions, open, rule, schedulerBots]);

  const normalizedTriggerInterval = Number(triggerIntervalSeconds);
  const triggerIntervalValid =
    Number.isInteger(normalizedTriggerInterval) &&
    normalizedTriggerInterval >= 1 &&
    normalizedTriggerInterval <= 86_400;

  const normalizedTimeout = Number(timeoutSecs);
  const timeoutValid =
    Number.isInteger(normalizedTimeout) && normalizedTimeout >= 1 && normalizedTimeout <= 86_400;

  const cronValid = cronExpression.trim().length > 0;
  const nameValid = name.trim().length > 0;
  const instructionValid = filterText.trim().length > 0;

  const toggleProject = (projectId: string, checked: boolean) => {
    setContainerIds((current) =>
      checked ? [...new Set([...current, projectId])] : current.filter((item) => item !== projectId),
    );
  };

  return (
    <Modal open={open} onOpenChange={onOpenChange}>
      <ModalContent size="lg" aria-describedby={undefined}>
        <ModalHeader>
          <ModalTitle>{rule ? '编辑自动导入规则' : '新建自动导入规则'}</ModalTitle>
          <ModalDescription>配置自动导入 Bot、执行方、周期和超时，由外部 Agent 扫描 Dima。</ModalDescription>
        </ModalHeader>
        <div className="max-h-[65vh] space-y-4 overflow-y-auto pr-1">
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="block space-y-1.5 text-sm font-medium text-foreground">
              <span>规则名称</span>
              <Input
                aria-label="规则名称"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="例如：研发高优待办同步"
              />
            </label>
            <label className="block space-y-1.5 text-sm font-medium text-foreground">
              <span>创建方式</span>
              <Input aria-label="创建方式" value="手动" disabled />
              <span className="block text-xs font-normal text-muted-foreground">
                当前产品不支持系统生成的自动导入配置。
              </span>
            </label>
          </div>
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            <span>导入指令</span>
            <Textarea
              aria-label="导入指令"
              value={filterText}
              onChange={(event) => setFilterText(event.target.value)}
              rows={4}
              placeholder="例如：导入需要研发处理且尚未完成的事项"
            />
            <span className="block text-xs font-normal text-muted-foreground">
              自动导入 Bot 将按该自然语言指令筛选待办导入范围。
            </span>
          </label>
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium text-foreground">Dima 空间 / 项目</legend>
            {projectsLoading ? <p className="m-0 text-xs text-muted-foreground">加载中…</p> : null}
            <div className="grid max-h-48 gap-2 overflow-y-auto sm:grid-cols-2">
              {projects.map((project) => (
                <label key={project.id} className="flex cursor-pointer items-start gap-2 rounded-lg border border-border p-3 text-xs">
                  <Checkbox
                    checked={containerIds.includes(project.id)}
                    onCheckedChange={(checked) => toggleProject(project.id, checked)}
                  />
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-foreground">{project.name}</span>
                    <span className="mt-0.5 block text-[11px] text-muted-foreground">{project.id}</span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <TodoAutomationScheduleFields
            enabled={rule?.status !== undefined ? rule.status === 'enabled' : true}
            scheduleMode={scheduleMode}
            onScheduleModeChange={setScheduleMode}
            triggerIntervalSeconds={triggerIntervalSeconds}
            onTriggerIntervalSecondsChange={setTriggerIntervalSeconds}
            cronExpression={cronExpression}
            onCronExpressionChange={setCronExpression}
            timeoutSecs={timeoutSecs}
            onTimeoutSecsChange={setTimeoutSecs}
            canSelectPresetCron={schedulerBots.length > 0}
          />
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            <span>待办执行方</span>
            <Select value={botId || undefined} onValueChange={setBotId} disabled={executorOptions.length === 0}>
              <SelectTrigger aria-label="选择待办执行方">
                <SelectValue placeholder="请选择发布后的 Bot 小队" />
              </SelectTrigger>
              <SelectContent>
                {executorOptions.map((team) => (
                  <SelectItem key={team.id} value={team.id}>
                    {team.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <span className="block text-xs font-normal text-muted-foreground">
              仅展示当前空间已发布、未归档的 Bot 小队。
            </span>
          </label>
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            <span>自动导入 Bot</span>
            <Select
              value={schedulerBotId || undefined}
              onValueChange={setSchedulerBotId}
              disabled={schedulerBots.length === 0}
            >
              <SelectTrigger aria-label="选择自动导入 Bot">
                <SelectValue placeholder="请选择当前空间可用的 Bot" />
              </SelectTrigger>
              <SelectContent>
                {schedulerBots.map((bot) => (
                  <SelectItem key={bot.botId} value={bot.botId}>
                    {bot.botName}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <span className="block text-xs font-normal text-muted-foreground">
              仅展示当前空间可用的 Bot，用于执行扫描与导入。
            </span>
          </label>
        </div>
        <ModalFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            loading={saving}
            disabled={
              containerIds.length === 0 ||
              !nameValid ||
              !instructionValid ||
              !botId ||
              !schedulerBotId ||
              !timeoutValid ||
              !cronValid ||
              (scheduleMode === 'interval' && !triggerIntervalValid)
            }
            onClick={() =>
              void onSave({
                name: name.trim(),
                sourceContainerIds: containerIds,
                filterText: filterText.trim(),
                botId,
                schedulerBotId,
                triggerIntervalSeconds:
                  scheduleMode === 'interval' ? normalizedTriggerInterval : DEFAULT_TRIGGER_INTERVAL_SECONDS,
                scheduleType: scheduleMode === 'interval' ? 'interval' : 'cron',
                cronExpression,
                timeoutSecs: normalizedTimeout,
              })
            }
          >
            保存
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
