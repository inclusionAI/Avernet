import { getCapabilities } from '@/capabilities';
import { RoutineExecutionEnvironment } from '@/components/BotWorkshop/Editor/RoutineExecutionEnvironment';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Segmented } from '@/components/ui/Segmented';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Textarea } from '@/components/ui/Textarea';
import type { BotEditorModel } from '@/domain/botEditor';
import {
  routineInstanceIds,
  routineInstanceMode,
  stageNames,
  validateCreateTarget,
  type ManagedRoutine,
  type RoutineContext,
  type RoutineForm,
  type RoutineStage,
} from '@/services/botScheduledTasks/types';
import {
  DEFAULT_ROUTINE_CRON,
  isRoutineSchedulePreset,
  ROUTINE_SCHEDULE_PRESETS,
} from '@/services/botWorkshop/routineSchedule';
import { useEffect, useRef, useState } from 'react';
import { RoutineCronPreview } from './RoutineCronPreview';
import { RoutineInstanceFixedSelect, RoutineInstanceMultiSelect } from './RoutineInstanceMultiSelect';
import { useRoutineModels } from './useRoutineModels';

/** 弹窗内的小节标题：与详情页分组称呼一致，弱化为眉题而不是大块标题。 */
function SectionLabel({ children }: { children: string }) {
  return <p className="m-0 text-xs font-semibold tracking-wide text-muted-foreground">{children}</p>;
}

export function RoutineFormDialog({
  context,
  original,
  editable,
  onClose,
  onSave,
  onLoadModels,
}: {
  context: RoutineContext;
  original?: ManagedRoutine;
  editable: boolean;
  onClose: () => void;
  onSave: (form: RoutineForm) => Promise<void>;
  onLoadModels: () => Promise<BotEditorModel[]>;
}) {
  const extension = getCapabilities().resolveRoutineExtension?.(context);
  const [form, setForm] = useState<RoutineForm>(() => {
    const initial: RoutineForm = original
      ? { ...original, timezone: original.timezone || 'Asia/Shanghai' }
      : {
          name: '',
          command: '',
          cron: DEFAULT_ROUTINE_CRON,
          enabled: true,
          timezone: 'Asia/Shanghai',
          timeoutSecs: 1800,
          runtime_stage: context.caller_mode ? 'online' : undefined,
        };
    return extension?.initialize(initial, Boolean(original)) ?? initial;
  });
  const [customCron, setCustomCron] = useState(!isRoutineSchedulePreset(form.cron));
  const { models, error: modelsError, loading: modelsLoading } = useRoutineModels(onLoadModels);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [error, setError] = useState('');
  const instanceMode = routineInstanceMode(context, form.runtime_stage);
  const instanceIds = routineInstanceIds(context, form.runtime_stage);
  useEffect(() => {
    if (!original && context.caller_mode && form.runtime_stage !== 'online')
      setForm((current) => ({
        ...current,
        runtime_stage: 'online',
        device_uuid: undefined,
        device_uuids: undefined,
        operator_id: undefined,
      }));
  }, [original, context.caller_mode, form.runtime_stage]);
  let targetError = '';
  try {
    if (!original) validateCreateTarget(context, form, 'current-user');
  } catch (reason) {
    targetError = (reason as Error).message;
  }
  let extensionError = '';
  let command = form.command;
  try {
    command = extension?.serialize(form).command ?? command;
  } catch (reason) {
    extensionError = (reason as Error).message;
  }
  const extensionProps = { form, editing: Boolean(original), disabled: !editable || saving, onChange: setForm };
  const valid =
    form.name.trim() &&
    command.trim() &&
    !extensionError &&
    form.cron.trim() &&
    Number.isInteger(form.timeoutSecs) &&
    form.timeoutSecs > 0 &&
    !targetError;
  async function save() {
    if (savingRef.current || !editable || !valid) return;
    savingRef.current = true;
    setSaving(true);
    setError('');
    try {
      await onSave(form);
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存失败，输入已保留');
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }
  return (
    <Modal
      open
      onOpenChange={(open) => {
        if (!open && !saving) onClose();
      }}
    >
      <ModalContent size="lg" className="gap-6">
        <ModalHeader>
          <ModalTitle>{original ? '编辑定时任务' : '创建定时任务'}</ModalTitle>
        </ModalHeader>
        <fieldset disabled={!editable || saving} className="m-0 min-w-0 space-y-7 border-0 p-0">
          <div className="space-y-5">
            <SectionLabel>基本信息</SectionLabel>
            <label className="block text-sm">
              任务名称
              <Input
                aria-label="任务名称"
                className="mt-2"
                placeholder="给任务一个可辨认的名字，如「每日站会日报」"
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </label>
            {context.bot_type === 'service' && (
              <div className="mt-3 grid gap-4 sm:grid-cols-2">
                <div className="space-y-1 text-sm">
                  <span>生效环境</span>
                  <Select
                    value={form.runtime_stage || ''}
                    disabled={Boolean(original) || !editable || saving}
                    onValueChange={(value) =>
                      setForm({
                        ...form,
                        runtime_stage: value as RoutineStage,
                        device_uuid: undefined,
                        device_uuids: undefined,
                        operator_id: undefined,
                      })
                    }
                  >
                    <SelectTrigger aria-label="生效环境">
                      <SelectValue placeholder="请选择生效环境" />
                    </SelectTrigger>
                    <SelectContent>
                      {(['draft', 'verify', 'online'] as const).map((stage) => (
                        <SelectItem key={stage} value={stage} disabled={context.caller_mode && stage !== 'online'}>
                          {stageNames[stage]}
                          {context.caller_mode && stage !== 'online' ? '（Caller 模式不支持）' : ''}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                {instanceMode === 'multiple' && !original && (
                  <RoutineInstanceMultiSelect
                    value={form.device_uuids || []}
                    options={instanceIds}
                    disabled={!editable || saving}
                    onChange={(device_uuids) => setForm({ ...form, device_uuids })}
                  />
                )}
                {instanceMode === 'multiple' && original && (
                  <RoutineInstanceFixedSelect value={form.device_uuid} options={instanceIds} />
                )}
                {!original && targetError && (
                  <p className="text-xs text-destructive sm:col-span-2" role="status">
                    {targetError}
                  </p>
                )}
                {!original && !targetError && instanceMode === 'defer' && (
                  <p className="text-xs text-muted-foreground sm:col-span-2" role="status">
                    该环境暂无已确认的运行实例清单，保存后由服务端解析目标；若环境未就绪，会提示先发布该环境。
                  </p>
                )}
                {original && (
                  <p className="text-xs text-muted-foreground sm:col-span-2">
                    执行目标已固定。更换环境或实例请创建新任务，避免改动其他目标上的同名任务。
                  </p>
                )}
              </div>
            )}
          </div>
          {extension?.renderConfiguration?.(extensionProps)}
          <div className="space-y-5">
            <SectionLabel>执行频率</SectionLabel>
            <Segmented
              aria-label="执行频率输入方式"
              className="w-fit"
              value={customCron ? 'custom' : 'preset'}
              options={[
                { value: 'preset', label: '常用频率' },
                { value: 'custom', label: '自定义 Cron' },
              ]}
              onChange={(value) => {
                const next = value === 'custom';
                setCustomCron(next);
                if (!next && !isRoutineSchedulePreset(form.cron)) setForm({ ...form, cron: DEFAULT_ROUTINE_CRON });
              }}
            />
            {customCron ? (
              <div className="space-y-2">
                <Input
                  aria-label="Cron 表达式"
                  className="font-mono"
                  value={form.cron}
                  onChange={(e) => setForm({ ...form, cron: e.target.value })}
                />
                <p className="m-0 text-xs text-muted-foreground">依次为分钟、小时、日期、月份、星期，不支持秒。</p>
              </div>
            ) : (
              <Select
                value={form.cron}
                disabled={!editable || saving}
                onValueChange={(cron) => setForm({ ...form, cron })}
              >
                <SelectTrigger aria-label="常用执行频率">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {ROUTINE_SCHEDULE_PRESETS.map((item) => (
                    <SelectItem key={item.value} value={item.value}>
                      {item.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
            <RoutineCronPreview
              cron={form.cron}
              timezone={form.timezone || 'Asia/Shanghai'}
              enabled={form.enabled !== false}
            />
          </div>
          <div className="space-y-5">
            {!extension && <SectionLabel>执行指令</SectionLabel>}
            {extension ? (
              extension.renderFields(extensionProps)
            ) : (
              <Textarea
                aria-label="执行指令"
                className="min-h-28 font-mono text-[13px] leading-6"
                placeholder={'到期后 Bot 将执行的指令，例如：\n总结今天群里的重点讨论，整理成一份日报'}
                value={form.command}
                onChange={(e) => setForm({ ...form, command: e.target.value })}
              />
            )}
            {extensionError && (
              <p role="status" className="text-xs text-destructive">
                {extensionError}
              </p>
            )}
          </div>
          <RoutineExecutionEnvironment
            modelControl={extension?.renderModel?.({
              ...extensionProps,
              models,
              loading: modelsLoading,
              error: modelsError,
            })}
            form={form}
            models={models}
            loading={modelsLoading}
            error={modelsError}
            allowDefaultModel={!original?.model}
            showDivider={false}
            onChange={(value) => setForm({ ...form, ...value })}
          />
        </fieldset>
        {!editable && !saving && (
          <p className="text-sm text-destructive" role="alert">
            当前无法编辑，请到 Bot 列表确认权限及编辑锁后再保存。当前输入已保留。
          </p>
        )}
        {error && (
          <p className="text-sm text-destructive" role="alert">
            {error}
          </p>
        )}
        <ModalFooter>
          <Button variant="secondary" disabled={saving} onClick={onClose}>
            取消
          </Button>
          <Button loading={saving} disabled={!valid || !editable || saving} onClick={() => void save()}>
            保存
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
