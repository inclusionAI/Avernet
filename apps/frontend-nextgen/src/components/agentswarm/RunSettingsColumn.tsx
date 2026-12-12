/**
 * 运行设置: the execution Bot, the run-level model and the limits that bound a
 * run, plus the pre-submit check list.
 *
 * Split from the form because it answers a different question — "how will this
 * run, and may I send it?" rather than "what should it do" — and the form had
 * grown past a size a reader could hold at once.
 */
import { RunOptionsPanel } from './RunOptionsPanel';
import { IdentityBotPicker } from './IdentityBotPicker';
import type { IdentityOption } from '@/domain/agentswarm/identityOptions';
import type { ComputeDraft, DraftIssue } from '@/domain/agentswarm/draft';

export interface RunSettingsColumnProps {
  draft: ComputeDraft;
  onChange: (draft: ComputeDraft) => void;
  identityOptions: IdentityOption[];
  identityLoading?: boolean;
  identityError?: string | null;
  models?: readonly string[];
  modelsHint?: string;
  showFieldErrors: boolean;
  issueFor: (key: 'identity') => DraftIssue | undefined;
  botRelevant: boolean;
  rosterSize: number;
  readyCount: number;
}

export function RunSettingsColumn({
  draft,
  onChange,
  identityOptions,
  identityLoading = false,
  identityError = null,
  models,
  modelsHint,
  showFieldErrors,
  issueFor,
  botRelevant,
  rosterSize,
  readyCount,
}: RunSettingsColumnProps) {
  return (
        <aside
          aria-label="运行设置"
          className="min-w-0 space-y-6 border-t border-border pt-5 xl:border-l xl:border-t-0 xl:pl-6 xl:pt-0 xl:sticky xl:top-0 xl:self-start"
        >
          <section className="space-y-4">
            <h2 className="m-0 text-base font-semibold">运行设置</h2>
            {/* Only rendered when the run provisions Bots — an llm-only draft has
                no source to choose, so the control would be a dead affordance. */}
            {botRelevant ? (
              <div className="space-y-2">
                <IdentityBotPicker
                  options={identityOptions}
                  value={draft.identityBotId}
                  onChange={(identityBotId) => onChange({ ...draft, identityBotId })}
                  loading={identityLoading}
                  error={identityError}
                />
                {showFieldErrors && issueFor('identity') ? (
                  <p role="alert" className="text-xs text-destructive">
                    {issueFor('identity')?.message}
                  </p>
                ) : null}
              </div>
            ) : null}
            <RunOptionsPanel
              options={draft.options}
              onChange={(options) => onChange({ ...draft, options })}
              models={models}
              modelsHint={modelsHint}
            />
          </section>

          <section className="space-y-3 border-t border-border pt-5">
            <h3 className="m-0 text-sm font-semibold">提交前检查</h3>
            <dl className="m-0 space-y-3 text-xs">
              <div className="flex justify-between gap-3">
                <dt className="text-muted-foreground">计算目标</dt>
                <dd className="m-0">{draft.goal.trim() ? '已填写' : '待填写'}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted-foreground">Agent 基础信息</dt>
                <dd className="m-0">
                  {readyCount} / {rosterSize} 已填写
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted-foreground">执行限制</dt>
                <dd className="m-0">{draft.options ? '自定义' : '平台默认'}</dd>
              </div>
            </dl>
            <p className="m-0 text-xs leading-5 text-muted-foreground">
              Agent 定义构成可用池，实际启动数由编排决定。不自动继承聊天、附件或 Bot 能力。
            </p>
          </section>
        </aside>
  );
}
