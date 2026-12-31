import type { TaskEscortWorkflowItem } from '@/components/BotWorkshop/TaskEscort/types';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Card } from '@/components/ui/Card';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Switch } from '@/components/ui/Switch';
import type { BotServiceMode } from '@/domain/botWorkshop';
import {
  canUseBindingRelease,
  changesServiceLock,
  draftFrom,
  retainedLockId,
  toConfig,
  unchangedServiceLock,
  type BindingDraft,
  type WorkflowBindingConfig,
  type WorkflowBindingReleaseLabel,
} from '@/domain/taskEscortWorkflowBinding';
import { bindingCardPolicy, missingGrantHint, type WorkflowBindingState } from '@/hooks/useTaskEscortWorkflowBindings';
import { ChevronDown, History, Workflow, Zap } from 'lucide-react';
import { useId, useRef, useState } from 'react';

interface Props {
  workflow: TaskEscortWorkflowItem;
  selected: boolean;
  selectionDisabled?: boolean;
  hasExactTarget: boolean;
  serviceMode: BotServiceMode;
  editable: boolean;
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
  serviceMode,
  editable: parentEditable,
  state,
  onSelect,
  onSave,
}: Props) {
  const titleId = useId();
  // Keep only user edits: the release read may finish after the dialog opens.
  const [edits, setEdits] = useState<Partial<BindingDraft> | null>(null);
  const pendingFollow = useRef(false);
  const [confirmFollow, setConfirmFollow] = useState(false);
  const [pickingRelease, setPickingRelease] = useState(false);
  const title = workflow.title || workflow.workflowId;
  const permission = state.permission.kind === 'ready' ? state.permission.value : null;
  const history = state.releases.kind === 'ready' ? state.releases.value : null;
  const active = history?.active;
  const policy = bindingCardPolicy(state, serviceMode, parentEditable);
  const { options: releases, allowFollow, activeReleaseId, canManage: editable } = policy;
  const initialDraft = draftFrom(permission, policy);
  // A late access denial leaves the dialog open for inspection, never as a preview of unsaved changes.
  const draft = edits && (editable ? { ...initialDraft, ...edits } : initialDraft);
  const displayedMode = editable ? draft?.mode : permission?.versionMode;
  const readingPermission = hasExactTarget && state.permission.kind === 'loading';
  const locked = permission?.versionMode === 'lock';
  const lockedReleaseId = retainedLockId(permission);
  const primary = releases.find((release) => release.releaseId === lockedReleaseId);
  const serviceBot = permission?.botType === 'service';
  const serviceLock = serviceBot && lockedReleaseId !== null;
  const pendingId = permission?.pendingReleaseId ?? null;
  const pending = releases.find((release) => release.releaseId === pendingId);
  const retainedReleaseId = primary ? null : lockedReleaseId;
  const liveLabel = primary ? releaseLabel(primary) : `发布 ${permission?.primaryReleaseId ?? '未知'}`;
  const pendingLabel = pending ? releaseLabel(pending) : `发布 ${pendingId}`;
  const hasPending = Boolean(pendingId);
  const enabled = permission?.bindingEnabled === 1 && !permission.lockUnavailable;
  const online = serviceLock && enabled;
  const releasePlaceholder =
    state.releases.kind === 'loading'
      ? '正在读取发布列表…'
      : state.releases.kind === 'error'
      ? '发布列表读取失败'
      : releases.length
      ? '请选择已发布版本'
      : '没有可选的发布版本';
  const newest = releases[0];
  const hasNewRelease = Boolean(primary && newest && newest.deployNumber > (pending ?? primary).deployNumber);
  const needsLock = serviceBot && history !== null && !allowFollow && permission?.versionMode === 'follow';
  const canEdit =
    editable &&
    hasExactTarget &&
    Boolean(permission) &&
    !state.saveError &&
    !state.saving &&
    (allowFollow || Boolean(lockedReleaseId) || releases.length > 0);
  const changingLock = Boolean(permission && draft?.releaseId && changesServiceLock(permission, draft.releaseId));
  const selection = draft ? toConfig(draft, permission, policy) : null;
  const config = permission && selection && unchangedServiceLock(permission, selection) ? null : selection;
  const serviceHint =
    !serviceBot || !policy.typeMatches
      ? null
      : online
      ? '保存只会暂存所选版本，线上版本保持不变。待发布版本仅在确认切流后生效。'
      : serviceLock
      ? '请先启用原锁定版本并保存，再选择其他版本。'
      : !history
      ? '工作流发布情况尚未确认，服务 Bot 暂不能跟随默认运行版本。'
      : allowFollow
      ? '此工作流从未发布，服务 Bot 暂可跟随默认运行版本。通过标准编辑器首次发布工作流时，若此 Bot 的草稿绑定已启用且仍在跟随，系统会自动锁定首发版本，不会发布 Bot。'
      : '为避免默认版本变化影响线上服务，服务 Bot 必须锁定已发布版本，不能跟随默认运行版本。';
  const permissionHint = !hasExactTarget
    ? '缺少明确的 Bot 或 Owner，暂不能配置绑定。'
    : state.permission.kind === 'error'
    ? state.permission.message
    : state.permission.kind === 'ready' && !permission
    ? missingGrantHint
    : permission && !policy.typeMatches
    ? 'Bot 类型与绑定权限不一致，当前仅可查看。请刷新 Bot 详情和绑定。'
    : permission && !permission.canManageBinding
    ? '当前仅可查看绑定和发布记录，修改绑定需要此 Bot 的管理权限。'
    : null;
  const releaseError =
    state.releases.kind === 'error' && state.releases.message !== permissionHint ? state.releases.message : null;

  function toggle(checked: boolean) {
    if (!canEdit || permission?.lockUnavailable || hasPending) return;
    const update = toConfig({ ...initialDraft, enabled: checked }, permission, policy);
    // A legacy service follow needs an explicit lock choice, not a policy rewrite by the switch.
    if (!update || needsLock) setEdits({ enabled: checked });
    else void onSave(update);
  }

  function changeMode(mode: BindingDraft['mode']) {
    if (!canEdit || (mode === 'follow' && !allowFollow)) return;
    if (locked && mode === 'follow') pendingFollow.current = true;
    else setEdits({ ...edits, mode });
  }

  function afterModeSelection() {
    // Let the picker finish handling Enter before the confirmation takes keyboard focus.
    if (!pendingFollow.current) return;
    pendingFollow.current = false;
    setConfirmFollow(true);
  }

  async function saveDraft() {
    if (canEdit && config && (await onSave(config))) setEdits(null);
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
                    ? `${online ? '线上版本：' : '锁定 '}${liveLabel}`
                    : `跟随默认运行版本${active ? ` · ${releaseLabel(active)}` : ''}`}
                </Badge>
              )}
            {hasPending && <Badge tone="warning">待发布版本：{pendingLabel}</Badge>}
            {hasNewRelease && (
              <Button
                variant="ghost"
                size="sm"
                className="h-auto rounded-full p-0"
                disabled={!canEdit}
                onClick={() => {
                  setEdits({ mode: 'lock' });
                  setPickingRelease(true);
                }}
              >
                <Badge tone="primary">
                  <Zap aria-hidden className="mr-1 size-3" />
                  新版本 {releaseLabel(newest)}
                </Badge>
              </Button>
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
            onClick={() => setEdits({})}
          >
            绑定态 <ChevronDown aria-hidden className="size-3" />
          </Button>
        </div>
        <Switch
          aria-label={`启用绑定：${title}`}
          checked={enabled}
          disabled={!canEdit || permission?.lockUnavailable || hasPending}
          loading={state.saving}
          onCheckedChange={toggle}
        />
        <Button
          variant="ghost"
          size="icon"
          aria-label={`发布版本：${title}`}
          disabled={readingPermission || state.saving}
          onClick={() => setEdits({})}
        >
          <History aria-hidden className="size-4" />
        </Button>
      </div>
      {permissionHint && <p className="text-xs text-muted-foreground">{permissionHint}</p>}
      {hasPending && editable && (
        <p className="text-xs text-muted-foreground">请先在「绑定态」中选回线上版本并保存，取消暂存后再停用绑定。</p>
      )}
      {serviceHint && !locked && (
        <p className="text-xs text-muted-foreground">
          {editable && permission?.versionMode === null && active && activeReleaseId
            ? `启用时将锁定当前默认版本 ${releaseLabel(active)}。`
            : serviceHint}
        </p>
      )}
      {releaseError && <p className="text-xs text-destructive">{releaseError}</p>}
      {state.saveError && !draft && (
        <p role="alert" className="text-xs text-destructive">
          {state.saveError}
        </p>
      )}

      <Modal
        open={draft !== null}
        onOpenChange={(open) => {
          if (!open && !state.saving) {
            setConfirmFollow(false);
            setPickingRelease(false);
            setEdits(null);
          }
        }}
      >
        {draft && (
          <ModalContent size="md">
            <ModalHeader>
              <ModalTitle>{title} · 工作流绑定</ModalTitle>
              <ModalDescription>
                {editable
                  ? '绑定设置仅影响此 Bot 能否启动该工作流及使用的版本，不修改工作流定义。'
                  : '当前为只读模式，可查看绑定和发布记录。'}
              </ModalDescription>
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
                      {release.releaseId === activeReleaseId ? '（默认）' : ''}
                    </li>
                  ))}
                </ul>
              )}
              {permissionHint && <p className="text-xs text-muted-foreground">{permissionHint}</p>}
              {online && <p>线上版本：{liveLabel}</p>}
              {hasPending && <p>待发布版本：{pendingLabel}</p>}
              {serviceHint && <p className="text-xs text-muted-foreground">{serviceHint}</p>}
              {editable && hasPending && online && (
                <p>
                  {draft.releaseId === lockedReleaseId
                    ? '保存后将取消暂存，继续使用线上版本。'
                    : '如需取消暂存，请选回线上版本并保存。取消暂存后才能停用绑定。'}
                </p>
              )}
              {editable && changingLock && (!enabled || !draft.enabled) && (
                <p>换版时绑定必须保持启用，不能同时更换版本和切换启用状态。</p>
              )}
              {editable && needsLock && <p>当前保存的策略仍是跟随。请选择已发布版本并保存，才能改为锁定。</p>}
              {permission?.lockUnavailable && (
                <p>
                  原锁定版本不属于当前工作流。
                  {editable && `请重新选择已发布版本${allowFollow ? '，或改为跟随默认运行版本' : ''}。`}
                </p>
              )}
              {permission && (
                <>
                  <div className="flex items-center justify-between">
                    <span>启用绑定</span>
                    <Switch
                      aria-label="启用绑定"
                      checked={draft.enabled}
                      disabled={!canEdit || hasPending}
                      onCheckedChange={(enabled) => setEdits({ ...edits, enabled })}
                    />
                  </div>
                  <Select value={displayedMode ?? ''} disabled={!canEdit} onValueChange={changeMode}>
                    <SelectTrigger aria-label="版本策略">
                      <SelectValue placeholder="未配置" />
                    </SelectTrigger>
                    <SelectContent onCloseAutoFocus={afterModeSelection}>
                      <SelectItem value="follow" disabled={!allowFollow}>
                        跟随默认运行版本
                      </SelectItem>
                      <SelectItem value="lock" disabled={!releases.length && !lockedReleaseId}>
                        锁定已发布版本
                      </SelectItem>
                    </SelectContent>
                  </Select>
                  {displayedMode === 'follow' && !serviceBot && (
                    <p className="text-xs text-muted-foreground">工作流发布或回滚后，新任务使用的默认版本可能变化。</p>
                  )}
                  {displayedMode === 'lock' && (
                    <Select
                      open={canEdit && pickingRelease}
                      onOpenChange={setPickingRelease}
                      value={canUseBindingRelease(draft.releaseId, permission, releases) ? draft.releaseId : ''}
                      disabled={!canEdit || (releases.length === 0 && !retainedReleaseId && !pendingId)}
                      onValueChange={(releaseId) => setEdits({ ...edits, releaseId })}
                    >
                      <SelectTrigger aria-label="锁定已发布版本">
                        <SelectValue placeholder={releasePlaceholder} />
                      </SelectTrigger>
                      <SelectContent>
                        {retainedReleaseId && (
                          <SelectItem value={retainedReleaseId}>
                            {online ? '线上版本' : '当前锁定'}（
                            {state.releases.kind === 'ready' ? '不在列表' : '发布列表未确认'}） · {retainedReleaseId}
                          </SelectItem>
                        )}
                        {pendingId && !pending && <SelectItem value={pendingId}>待发布版本 · {pendingId}</SelectItem>}
                        {releases.map((release) => (
                          <SelectItem key={release.releaseId} value={release.releaseId}>
                            {releaseLabel(release)}
                            {online && release.releaseId === lockedReleaseId ? '（线上）' : ''}
                            {release.releaseId === pendingId ? '（待发布）' : ''}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  )}
                  <ConfirmDialog
                    open={canEdit && confirmFollow}
                    title="确认解除版本锁定？"
                    description={`保存后，「${title}」将不再锁定当前版本。工作流发布或回滚时，新任务可能使用不同的版本，已启动的任务不受影响。`}
                    confirmText="确认跟随默认运行版本"
                    onCancel={() => setConfirmFollow(false)}
                    onConfirm={() => {
                      if (canEdit && allowFollow) setEdits({ ...edits, mode: 'follow' });
                      setConfirmFollow(false);
                    }}
                  />
                </>
              )}
              {state.saveError && (
                <p role="alert" className="text-xs text-destructive">
                  {state.saveError}
                </p>
              )}
            </div>
            <ModalFooter>
              <Button variant="secondary" disabled={state.saving} onClick={() => setEdits(null)}>
                {permission && editable ? '取消' : '关闭'}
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
