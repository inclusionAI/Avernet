import type { TaskEscortWorkflowItem } from '@/components/BotWorkshop/TaskEscort/types';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Card } from '@/components/ui/Card';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Switch } from '@/components/ui/Switch';
import type {
  WorkflowBindingConfig,
  WorkflowBindingReleaseLabel,
} from '@/domain/taskEscortWorkflowBinding';
import { ChevronDown, History, Workflow, Zap } from 'lucide-react';
import { useId, useState } from 'react';
import { addPermissionHint, type WorkflowBindingState } from '@/hooks/useTaskEscortWorkflowBindings';
import { canUseBindingRelease, draftFrom, retainedLockId, toConfig, type BindingDraft } from '@/domain/taskEscortWorkflowBinding';

interface Props {
  workflow: TaskEscortWorkflowItem;
  selected: boolean;
  selectionDisabled?: boolean;
  hasExactTarget: boolean;
  state: WorkflowBindingState;
  onSelect: () => void;
  onSave: (config: WorkflowBindingConfig) => Promise<boolean>;
}

function releaseLabel(release: WorkflowBindingReleaseLabel): string {
  return `V${release.version} #${release.deployNumber}${release.tagName ? ` · ${release.tagName}` : ''}`;
}

export default function WorkflowBindingCard({
  workflow,
  selected,
  selectionDisabled,
  hasExactTarget,
  state,
  onSelect,
  onSave,
}: Props) {
  const titleId = useId();
  const [draft, setDraft] = useState<BindingDraft | null>(null);
  const title = workflow.title || workflow.workflowId;
  const permission = state.permission.kind === 'ready' ? state.permission.value : null;
  const releases =
    state.releases.kind === 'ready'
      ? state.releases.value.options.filter(
          (release) => !permission?.lockUnavailable || release.releaseId !== permission.primaryReleaseId,
        )
      : [];
  const active = state.releases.kind === 'ready' ? state.releases.value.active : null;
  const readingPermission = hasExactTarget && state.permission.kind === 'loading';
  const locked = permission?.versionMode === 'lock';
  const lockedReleaseId = retainedLockId(permission);
  const primary = releases.find((release) => release.releaseId === lockedReleaseId);
  const retainedReleaseId = primary ? null : lockedReleaseId;
  const releasePlaceholder =
    state.releases.kind === 'loading'
      ? '正在读取发布列表…'
      : state.releases.kind === 'error'
      ? '发布列表读取失败'
      : releases.length
      ? '请选择已发布版本'
      : '没有可选的发布版本';
  const newest = releases[0];
  const hasNewRelease = Boolean(primary && newest && newest.deployNumber > primary.deployNumber);
  const enabled = permission?.bindingEnabled === 1 && !permission.lockUnavailable;
  const canEdit = Boolean(permission) && !state.saveError;
  const config = draft ? toConfig(draft, permission, releases) : null;
  const permissionHint = !hasExactTarget
    ? '缺少明确的 Bot 或 Owner，暂不能配置绑定。'
    : state.permission.kind === 'error'
    ? state.permission.message
    : state.permission.kind === 'ready' && !permission
    ? addPermissionHint
    : null;
  const releaseError =
    state.releases.kind === 'error' && state.releases.message !== permissionHint ? state.releases.message : null;

  function toggle(checked: boolean) {
    const next = { ...draftFrom(permission), enabled: checked };
    const update = toConfig(next, permission, releases);
    if (update) void onSave(update);
    else setDraft(next); // Do not silently replace a missing/unavailable locked release.
  }

  async function saveDraft() {
    if (config && (await onSave(config))) setDraft(null);
  }

  return (
    <Card
      role="group"
      aria-labelledby={titleId}
      className={`space-y-2 p-3 shadow-sm ${selected ? 'border-primary/50' : ''}`}
    >
      <div className="flex items-center gap-3">
        <span className="shrink-0 rounded-lg bg-primary/10 p-2.5 text-primary">
          <Workflow aria-hidden className="size-5" />
        </span>
        <div className="min-w-0 flex-1 space-y-1">
          <Button
            variant="ghost"
            size="sm"
            className="h-auto max-w-full justify-start p-0 text-left text-sm font-semibold"
            aria-pressed={selected}
            aria-label={`查看流程：${title}`}
            disabled={selectionDisabled && !selected}
            onClick={onSelect}
          >
            <span id={titleId} className="truncate">
              {title}
            </span>
          </Button>
          <div className="flex flex-wrap gap-1">
            <Badge tone={permission?.lockUnavailable ? 'warning' : enabled ? 'success' : 'neutral'}>
              {permission?.lockUnavailable
                ? '待重新选版'
                : permission
                ? enabled
                  ? '已启用'
                  : permission.bindingEnabled === 0
                  ? '已停用'
                  : '未配置'
                : !hasExactTarget || state.permission.kind === 'error'
                ? '绑定不可用'
                : state.permission.kind === 'loading'
                ? '读取绑定中…'
                : '未绑定'}
            </Badge>
            {permission &&
              !permission.lockUnavailable &&
              permission.bindingEnabled !== null &&
              permission.versionMode && (
                <Badge>
                  {locked
                    ? `锁定 ${primary ? releaseLabel(primary) : `发布 ${permission.primaryReleaseId ?? '未知'}`}`
                    : `跟随默认运行版本${active ? ` · ${releaseLabel(active)}` : ''}`}
                </Badge>
              )}
            {hasNewRelease && (
              <Badge tone="primary">
                <Zap aria-hidden className="mr-1 size-3" />
                新版本 {releaseLabel(newest)}
              </Badge>
            )}
            {state.releases.kind === 'ready' && (
              <Badge tone="warning">{releases.length ? `可选发布 ${releases.length} 个` : '无可选发布'}</Badge>
            )}
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="h-auto gap-1 p-0 text-primary"
            disabled={readingPermission || state.saving}
            onClick={() => setDraft(draftFrom(permission))}
          >
            绑定态 <ChevronDown aria-hidden className="size-3" />
          </Button>
        </div>
        <Switch
          aria-label={`启用绑定：${title}`}
          checked={enabled}
          disabled={!canEdit || permission?.lockUnavailable}
          loading={state.saving}
          onCheckedChange={toggle}
        />
        <Button
          variant="ghost"
          size="icon"
          aria-label={`发布版本：${title}`}
          disabled={readingPermission || state.saving}
          onClick={() => setDraft(draftFrom(permission))}
        >
          <History aria-hidden className="size-4" />
        </Button>
      </div>
      {permissionHint && <p className="text-xs text-muted-foreground">{permissionHint}</p>}
      {releaseError && <p className="text-xs text-destructive">{releaseError}</p>}
      {state.saveError && !draft && (
        <p role="alert" className="text-xs text-destructive">
          {state.saveError}
        </p>
      )}

      <Modal
        open={draft !== null}
        onOpenChange={(open) => {
          if (!open && !state.saving) setDraft(null);
        }}
      >
        {draft && (
          <ModalContent size="md">
            <ModalHeader>
              <ModalTitle>{title} · 工作流绑定</ModalTitle>
              <ModalDescription>绑定配置与 DAG/YAML 编辑独立。</ModalDescription>
            </ModalHeader>
            <div className="space-y-3 text-sm">
              <p>
                默认运行版本：
                {state.releases.kind === 'not-requested'
                  ? '未读取'
                  : state.releases.kind === 'loading'
                  ? '读取中…'
                  : state.releases.kind === 'error'
                  ? '读取失败'
                  : active
                  ? releaseLabel(active)
                  : '暂无默认版本'}
              </p>
              {releaseError && <p className="text-xs text-destructive">{releaseError}</p>}
              {releases.length > 0 && (
                <ul
                  aria-label="已发布版本"
                  className="max-h-32 space-y-1 overflow-y-auto rounded-md border border-input px-3 py-2 text-xs"
                >
                  {releases.map((release) => (
                    <li key={release.releaseId}>
                      {releaseLabel(release)}
                      {release.deployNumber === active?.deployNumber ? '（默认）' : ''}
                    </li>
                  ))}
                </ul>
              )}
              {permissionHint && <p className="text-xs text-muted-foreground">{permissionHint}</p>}
              {permission?.lockUnavailable && (
                <p>原锁定版本不属于当前工作流。请选择新的发布版本，或改为跟随默认运行版本。</p>
              )}
              {permission && (
                <>
                  <div className="flex items-center justify-between">
                    <span>启用绑定</span>
                    <Switch
                      aria-label="启用绑定"
                      checked={draft.enabled}
                      disabled={!canEdit || state.saving}
                      onCheckedChange={(next) => setDraft({ ...draft, enabled: next })}
                    />
                  </div>
                  <Select
                    value={draft.mode}
                    disabled={!canEdit || state.saving}
                    onValueChange={(mode: BindingDraft['mode']) => setDraft({ ...draft, mode })}
                  >
                    <SelectTrigger aria-label="版本策略">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="follow">跟随默认运行版本</SelectItem>
                      <SelectItem value="lock">锁定已发布版本</SelectItem>
                    </SelectContent>
                  </Select>
                  {draft.mode === 'lock' && (
                    <Select
                      value={canUseBindingRelease(draft.releaseId, permission, releases) ? draft.releaseId : ''}
                      disabled={!canEdit || state.saving || (releases.length === 0 && !retainedReleaseId)}
                      onValueChange={(releaseId) => setDraft({ ...draft, releaseId })}
                    >
                      <SelectTrigger aria-label="锁定已发布版本">
                        <SelectValue placeholder={releasePlaceholder} />
                      </SelectTrigger>
                      <SelectContent>
                        {retainedReleaseId && (
                          <SelectItem value={retainedReleaseId}>
                            当前锁定（{state.releases.kind === 'ready' ? '不在列表' : '发布列表未确认'}） ·{' '}
                            {retainedReleaseId}
                          </SelectItem>
                        )}
                        {releases.map((release) => (
                          <SelectItem key={release.releaseId} value={release.releaseId}>
                            {releaseLabel(release)}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  )}
                </>
              )}
              {state.saveError && (
                <p role="alert" className="text-xs text-destructive">
                  {state.saveError}
                </p>
              )}
            </div>
            <ModalFooter>
              <Button variant="secondary" disabled={state.saving} onClick={() => setDraft(null)}>
                {permission ? '取消' : '关闭'}
              </Button>
              {permission && (
                <Button loading={state.saving} disabled={!canEdit || !config} onClick={() => void saveDraft()}>
                  保存绑定
                </Button>
              )}
            </ModalFooter>
          </ModalContent>
        )}
      </Modal>
    </Card>
  );
}
