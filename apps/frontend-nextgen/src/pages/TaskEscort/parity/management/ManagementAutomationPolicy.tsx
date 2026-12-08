import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Switch } from '@/components/ui/Switch';
import { managementTime } from '@/domain/taskEscortParity/management';
import type { ManagementPolicy, ManagementRecordKind } from '@/domain/taskEscortParity/managementTypes';
import type { ManagementPolicyWrite } from '@/domain/taskEscortParity/managementWriteTypes';
import { useState, type ReactNode } from 'react';
import { Fields, yesNo } from './ManagementPrimitives';

export type AutomationPolicySection = 'environment' | ManagementRecordKind;
export type AutomationPolicyChanges = Partial<Omit<ManagementPolicyWrite, 'expectedVersion'>>;
type Impact = NonNullable<ManagementPolicy['minimumImpact']>;
const impactLabel: Record<Impact, string> = { medium: '中等及以上', high: '高等及以上' };

export function ManagementAutomationPolicy({
  policy: p,
  disabled,
  save,
  historyButton,
  historyPanel,
  feedback,
}: {
  policy: ManagementPolicy;
  disabled: boolean;
  save: (
    changes: AutomationPolicyChanges,
    section: AutomationPolicySection,
    success: string,
    clearSavedDraft?: () => void,
  ) => void;
  historyButton: (kind: ManagementRecordKind, label: string) => ReactNode;
  historyPanel: (kind: ManagementRecordKind) => ReactNode;
  feedback: (section: AutomationPolicySection) => ReactNode;
}) {
  const [planDraft, setPlanDraft] = useState<{ basis: string; time: string; impact: Impact }>();
  const [noticeDraft, setNoticeDraft] = useState<{ basis: string; text: string }>();
  const planBasis = JSON.stringify([p.dailyTime, p.minimumImpact, p.dailyConfigured]);
  const noticeBasis = JSON.stringify([p.notificationVersion, p.notificationRecipients]);
  // Keep failed edits available for comparison, but never silently rebase them onto changed fields.
  const stalePlan = !!planDraft && planDraft.basis !== planBasis;
  const staleNotice = !!noticeDraft && noticeDraft.basis !== noticeBasis;

  const plan = planDraft ?? { time: p.dailyTime, impact: p.minimumImpact ?? 'medium' };
  const serverRecipients = p.notificationRecipients?.join(', ') ?? '';
  const recipientsText = noticeDraft?.text ?? serverRecipients;
  const recipients = [...new Set(recipientsText.split(/[,，;；\s]+/).filter(Boolean))];
  const notificationVersion = p.notificationVersion;
  const canEditRecipients = notificationVersion !== null && p.notificationRecipients !== null;
  const validRecipients =
    recipients.length <= 20 && recipients.every((id) => /^[A-Za-z0-9][A-Za-z0-9_.@:-]{0,127}$/.test(id));
  const validPlan = /^([01]\d|2[0-3]):[0-5]\d$/.test(plan.time);
  const planChanges = { dailyConfigured: true, dailyTime: plan.time, minimumImpact: plan.impact };
  // The read model cannot always distinguish a legacy plan from an opted-in one at the same time/impact.
  const canSavePlan = !disabled && p.enabled && !stalePlan && validPlan;

  return (
    <>
      <section aria-label="自动任务执行环境" className="space-y-3 border-b border-border pb-3">
        <div className="flex flex-wrap items-center gap-3">
          <h3 className="text-sm font-medium">自动任务执行环境</h3>
          <Select
            value={p.executionEnvironment ?? ''}
            disabled={disabled}
            onValueChange={(value) => {
              if ((value === 'pre' || value === 'prod') && value !== p.executionEnvironment)
                save({ executionEnvironment: value }, 'environment', '执行环境已保存');
            }}
          >
            <SelectTrigger aria-label="自动任务执行环境" className="w-32">
              <SelectValue placeholder="未记录" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="pre">预发</SelectItem>
              <SelectItem value="prod">生产</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <p className="text-muted-foreground">选择后立即保存，自动分析、优化和通知由所选环境处理。</p>
        <Fields
          fields={[
            ['策略来源', { database: '数据库', environment: '环境配置', default: '服务端默认配置' }[p.source]],
            ['配置版本', p.version],
            ['更新时间', managementTime(p.updatedAtMs)],
          ]}
        />
        {feedback('environment')}
      </section>
      <section aria-label="自动分析设置" className="space-y-3 rounded-xl border border-border p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-medium">自动分析</h3>
          {historyButton('analysis', '查看自动分析记录')}
        </div>
        <div className="flex items-center gap-3">
          <Switch
            aria-label="自动分析"
            checked={p.enabled}
            disabled={disabled}
            onCheckedChange={(enabled) =>
              save({ enabled }, 'analysis', enabled ? '自动分析已开启' : '自动分析已关闭；已有任务继续处理')
            }
          />
          <span>{p.enabled ? '已开启' : '已关闭'}</span>
        </div>
        <p className="text-muted-foreground">
          失败后分析问题并生成建议，不修改工作流。开关立即保存，已有任务继续处理。
        </p>
        <h4 className="font-medium">每日草稿计划</h4>
        <Fields
          fields={[
            ['计划状态', p.dailyConfigured ? (p.enabled ? '已配置并开启' : '已配置，当前暂停') : '尚未启用'],
            [p.dailyConfigured ? '当前每日执行时间' : '初始草稿时间', p.dailyTime],
            ['时区', p.timezone],
            ['当前最低影响', p.minimumImpact === null ? '未记录' : impactLabel[p.minimumImpact]],
          ]}
        />
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1">
            <span>每日执行时间</span>
            <Input
              type="time"
              value={plan.time}
              disabled={disabled || !p.enabled || stalePlan}
              onChange={(event) => setPlanDraft({ basis: planBasis, time: event.target.value, impact: plan.impact })}
            />
          </label>
          <div className="space-y-1">
            <span>最低影响</span>
            <Select
              value={plan.impact}
              disabled={disabled || !p.enabled || stalePlan}
              onValueChange={(impact) => {
                if (impact === 'medium' || impact === 'high')
                  setPlanDraft({ basis: planBasis, time: plan.time, impact });
              }}
            >
              <SelectTrigger aria-label="最低影响" className="w-36">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="medium">{impactLabel.medium}</SelectItem>
                <SelectItem value="high">{impactLabel.high}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <Button
            size="sm"
            variant="outline"
            disabled={!canSavePlan}
            onClick={() => save(planChanges, 'analysis', '每日草稿计划已保存', () => setPlanDraft(undefined))}
          >
            保存每日草稿计划
          </Button>
        </div>
        {stalePlan && (
          <p className="text-muted-foreground">
            服务端计划已变化，请核对上方当前值后重新编辑。
            <Button variant="link" size="sm" disabled={disabled} onClick={() => setPlanDraft(undefined)}>
              使用当前计划
            </Button>
          </p>
        )}
        <p className="text-muted-foreground">
          {p.dailyConfigured
            ? '到点选择已有合格建议，不补扫或重新分析历史运行。'
            : '计划尚未保存；失败后自动分析由上方开关控制。'}
        </p>
        {feedback('analysis')}
        {historyPanel('analysis')}
      </section>
      <section aria-label="自动优化" className="space-y-3 rounded-xl border border-border p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-medium">自动优化</h3>
          {historyButton('optimization', '查看自动优化记录')}
        </div>
        {p.dailyConfigured ? (
          <div className="flex items-center gap-3">
            <Switch
              aria-label="自动生成优化草稿"
              checked={p.autoDraft}
              disabled={disabled || !p.enabled}
              onCheckedChange={(autoDraft) => save({ autoDraft }, 'optimization', '自动优化设置已保存')}
            />
            <span>自动生成优化草稿：{yesNo(p.autoDraft)}</span>
          </div>
        ) : p.enabled ? (
          <div className="space-y-2">
            <p>
              将保存上方计划：每天 {plan.time || '（请选择时间）'}（上海时间），{impactLabel[plan.impact]}
              影响；并开启自动优化。
            </p>
            <Button
              size="sm"
              disabled={!canSavePlan}
              onClick={() =>
                save({ ...planChanges, autoDraft: true }, 'optimization', '每日草稿计划和自动优化已开启', () =>
                  setPlanDraft(undefined),
                )
              }
            >
              保存计划并开启自动优化
            </Button>
          </div>
        ) : (
          <Button
            size="sm"
            variant="outline"
            disabled={disabled}
            onClick={() => save({ enabled: true }, 'optimization', '自动分析已开启，请确认上方每日计划后开启自动优化')}
          >
            开启自动分析
          </Button>
        )}
        <p className="text-muted-foreground">
          按每日计划从已有合格建议生成草稿，仍需人工审阅确认发布，不会自动部署。
          {!p.enabled && '自动分析已关闭；已有任务继续处理。'}
        </p>
        {feedback('optimization')}
        {historyPanel('optimization')}
      </section>
      <section aria-label="进化任务通知" className="space-y-3 rounded-xl border border-border p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-medium">进化任务通知</h3>
          {historyButton('notification', '查看通知异常')}
        </div>
        <Fields
          fields={[
            [
              '当前通知人（工号）',
              p.notificationRecipients === null
                ? '未记录'
                : p.notificationRecipients.join('、') || '未指定（按服务端负责人策略）',
            ],
            ['通知配置版本', notificationVersion],
          ]}
        />
        <p className="text-muted-foreground">手动和自动优化任务完成或失败的通知，不依赖自动分析开关。</p>
        <div className="flex flex-wrap items-end gap-3">
          <label className="w-full max-w-sm space-y-1">
            <span>通知人（工号）</span>
            <Input
              aria-label="通知人"
              value={recipientsText}
              disabled={disabled || !canEditRecipients || staleNotice}
              onChange={(event) => setNoticeDraft({ basis: noticeBasis, text: event.target.value })}
              placeholder="留空通知负责人；多个工号用逗号分隔"
            />
          </label>
          <Button
            size="sm"
            variant="outline"
            disabled={
              disabled ||
              !canEditRecipients ||
              staleNotice ||
              !validRecipients ||
              recipients.join(', ') === serverRecipients
            }
            onClick={() => {
              if (notificationVersion !== null)
                save(
                  { notificationRecipients: recipients, expectedNotificationVersion: notificationVersion },
                  'notification',
                  '通知人已保存',
                  () => setNoticeDraft(undefined),
                );
            }}
          >
            保存通知人
          </Button>
        </div>
        {staleNotice && (
          <p className="text-muted-foreground">
            服务端通知人配置已变化，请核对上方当前值后重新编辑。
            <Button variant="link" size="sm" disabled={disabled} onClick={() => setNoticeDraft(undefined)}>
              使用当前通知人
            </Button>
          </p>
        )}
        {!canEditRecipients && <p className="text-muted-foreground">服务端未提供完整通知配置，暂不能保存。</p>}
        <p className="text-muted-foreground">留空通知负责人（Owner）；填写后仅通知所填工号，最多 20 人。</p>
        {!validRecipients && (
          <p role="alert" className="text-destructive">
            {recipients.length > 20 ? '通知人不能超过 20 人。' : '通知人工号格式不正确。'}
          </p>
        )}
        {feedback('notification')}
        {historyPanel('notification')}
      </section>
    </>
  );
}
