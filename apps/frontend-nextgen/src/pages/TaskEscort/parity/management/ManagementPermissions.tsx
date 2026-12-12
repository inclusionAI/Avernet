import { Button } from '@/components/ui/Button';
import { Checkbox } from '@/components/ui/Checkbox';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import type { ManagementFacade, ManagementPermission } from '@/domain/taskEscortParity/managementTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useManagementMutation } from '@/hooks/taskEscortParity/useManagementMutation';
import { useTaskEscortManagementResource } from '@/hooks/taskEscortParity/useTaskEscortManagement';
import { managementService } from '@/services/taskEscortParity/managementService';
import { managementWrites } from '@/services/taskEscortParity/managementWrites';
import { type FormEvent, useCallback, useState } from 'react';
import { Fields, ReadState, yesNo } from './ManagementPrimitives';

type PanelProps = { context: TaskEscortParityContext };
const scopeKey = ({ scopeKey, userId, workflowId, ready }: TaskEscortParityContext) =>
  JSON.stringify([scopeKey, userId, workflowId, ready]);
const ownerLabel = (owner: string) => (owner === '*' ? '所有人' : owner);
const botLabel = (bot: string | null) => (bot === '*' ? '所有 bot' : bot ?? 'owner 级');
const permissionOptions = [
  ['canView', '查看'],
  ['canExecute', '执行'],
  ['canEdit', '编辑'],
] as const;
const newPermission = { botOwnerId: '', botId: '', canView: true, canExecute: true, canEdit: false };

function WriteFeedback({
  pending,
  error,
  success,
  refresh,
  reading,
}: Pick<ReturnType<typeof useManagementMutation>, 'pending' | 'error' | 'success'> & {
  refresh: () => void;
  reading: boolean;
}) {
  if (pending)
    return (
      <p role="status" className="text-muted-foreground">
        正在提交…
      </p>
    );
  if (error)
    return (
      <div className="flex flex-wrap items-center gap-2">
        <p role="alert" className="text-destructive">
          {error}
        </p>
        <Button size="sm" variant="outline" disabled={reading} onClick={refresh}>
          刷新配置
        </Button>
      </div>
    );
  if (success)
    return (
      <p role="status" className="text-success">
        {success}
      </p>
    );
  return null;
}

function PermissionPanel({ context }: PanelProps) {
  const { workflowId, userId } = context;
  const read = useCallback(
    (signal: AbortSignal) => managementService.permissions(workflowId, userId!, signal),
    [workflowId, userId],
  );
  const resource = useTaskEscortManagementResource(context, 'permissions', read, !!workflowId.trim());
  const mutation = useManagementMutation(context);
  const [draft, setDraft] = useState<typeof newPermission | null>(null);
  const [wildcardConfirmed, setWildcardConfirmed] = useState(false);
  const botOwnerId = draft?.botOwnerId.trim() ?? '';
  const botId = draft?.botId.trim() || null;
  const hasWildcard = botOwnerId === '*' || botId === '*';
  const writeDisabled =
    !context.ready || !userId?.trim() || !workflowId.trim() || resource.data === null || mutation.pending;
  const saveDisabled = writeDisabled || !botOwnerId || (hasWildcard && !wildcardConfirmed);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!userId || !draft || saveDisabled) return;
    if (
      resource.data?.some((p) => p.botOwnerId === botOwnerId && p.botId === botId) &&
      !window.confirm(`确认覆盖 Owner「${ownerLabel(botOwnerId)}」与 Bot「${botLabel(botId)}」的现有权限？`)
    )
      return;
    const { canView, canExecute, canEdit } = draft;
    void mutation.run(
      (signal) =>
        managementWrites.upsertPermission(
          workflowId,
          userId,
          { botOwnerId, botId, canView, canExecute, canEdit },
          signal,
        ),
      '权限已保存',
      () => {
        setDraft(null);
        resource.refresh();
      },
      resource.refresh,
    );
  }

  function remove({ id, botOwnerId, botId }: ManagementPermission) {
    if (!userId || writeDisabled || draft) return;
    if (
      !window.confirm(
        `确认删除 Owner「${ownerLabel(botOwnerId)}」与 Bot「${botLabel(botId)}」的权限？此操作会更改工作流访问范围。`,
      )
    )
      return;
    void mutation.run(
      (signal) => managementWrites.removePermission(workflowId, userId, { id, botOwnerId, botId }, signal),
      '权限已删除',
      resource.refresh,
      resource.refresh,
    );
  }

  return (
    <section aria-label="Bot 权限" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-medium">Bot 权限</h3>
        <Button
          size="sm"
          variant="outline"
          disabled={writeDisabled || !!draft}
          onClick={() => {
            mutation.clear();
            setWildcardConfirmed(false);
            setDraft(newPermission);
          }}
        >
          添加权限
        </Button>
      </div>
      <p className="text-muted-foreground">
        权限按 owner 与 bot 标识显示；* 为所有人 / 所有 bot。不会推断当前账号为管理员。
      </p>
      <ReadState resource={resource} />
      <WriteFeedback {...mutation} refresh={resource.refresh} reading={resource.loading} />
      {draft && (
        <form aria-label="添加权限" className="rounded-lg border border-border bg-muted/30 p-3" onSubmit={save}>
          <fieldset disabled={mutation.pending} className="min-w-0 space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1.5">
                <span className="block font-medium">Owner ID</span>
                <Input
                  required
                  value={draft.botOwnerId}
                  onChange={(event) => {
                    setWildcardConfirmed(false);
                    setDraft({ ...draft, botOwnerId: event.target.value });
                  }}
                />
              </label>
              <label className="space-y-1.5">
                <span className="block font-medium">Bot ID</span>
                <Input
                  value={draft.botId}
                  placeholder="留空为 owner 级"
                  onChange={(event) => {
                    setWildcardConfirmed(false);
                    setDraft({ ...draft, botId: event.target.value });
                  }}
                />
              </label>
            </div>
            <p className="text-muted-foreground">
              Bot ID 留空时保存为 owner 级权限（该 Owner 的所有 Bot）；输入 * 时使用对应通配范围。
            </p>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              {permissionOptions.map(([key, label]) => (
                <label key={key} className="flex items-center gap-2">
                  <Checkbox
                    checked={draft[key]}
                    onCheckedChange={(checked) => {
                      setWildcardConfirmed(false);
                      setDraft({ ...draft, [key]: checked });
                    }}
                  />
                  {label}
                </label>
              ))}
            </div>
            {hasWildcard && (
              <label className="flex items-start gap-2 rounded-lg border border-border bg-background p-3">
                <Checkbox checked={wildcardConfirmed} onCheckedChange={setWildcardConfirmed} />
                <span>
                  确认使用通配权限：Owner「{ownerLabel(botOwnerId)}」 / Bot「{botLabel(botId)}」
                </span>
              </label>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setDraft(null);
                  mutation.clear();
                }}
              >
                取消
              </Button>
              <Button size="sm" type="submit" disabled={saveDisabled}>
                保存权限
              </Button>
            </div>
          </fieldset>
        </form>
      )}
      {resource.data?.length === 0 && <Empty compact title="暂无 Bot 权限" />}
      <ul className="space-y-3">
        {resource.data?.map((p) => (
          <li key={p.id} className="space-y-3 rounded-lg border border-border p-3">
            <Fields
              fields={[
                ['Owner', ownerLabel(p.botOwnerId)],
                ['Bot', botLabel(p.botId)],
                ['查看', yesNo(p.canView)],
                ['执行', yesNo(p.canExecute)],
                ['编辑', yesNo(p.canEdit)],
              ]}
            />
            <Button size="sm" variant="destructive" disabled={writeDisabled || !!draft} onClick={() => remove(p)}>
              删除权限
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ManagementPermissions({ context }: PanelProps) {
  return <PermissionPanel key={scopeKey(context)} context={context} />;
}

type FacadeDraft = { mode: 'bind' | 'remark'; command: string; remark: string };

function FacadePanel({ context }: PanelProps) {
  const { workflowId, userId } = context;
  const read = useCallback(
    (signal: AbortSignal) => managementService.facades(workflowId, userId!, signal),
    [workflowId, userId],
  );
  const resource = useTaskEscortManagementResource(context, 'facades', read, !!workflowId.trim());
  const mutation = useManagementMutation(context);
  const [draft, setDraft] = useState<FacadeDraft | null>(null);
  const writeDisabled =
    !context.ready || !userId?.trim() || !workflowId.trim() || resource.data === null || mutation.pending;
  const binding = draft?.mode === 'bind';
  const hasCommand = resource.data?.some(
    (facade) => facade.command === (binding ? draft.command.trim() : draft?.command),
  );
  const saveDisabled = writeDisabled || (binding ? !draft.command.trim() || hasCommand : !hasCommand);

  function open(next: FacadeDraft) {
    mutation.clear();
    setDraft(next);
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!userId || !draft || saveDisabled) return;
    const saved = () => {
      setDraft(null);
      resource.refresh();
    };
    if (draft.mode === 'bind') {
      const command = draft.command.trim();
      const remark = draft.remark.trim();
      void mutation.run(
        (signal) => managementWrites.bindFacade(workflowId, userId, { command, ...(remark ? { remark } : {}) }, signal),
        '命令已绑定',
        saved,
        resource.refresh,
      );
    } else {
      const { command, remark } = draft;
      void mutation.run(
        (signal) => managementWrites.updateFacade(workflowId, userId, { command, remark }, signal),
        '备注已更新',
        saved,
        resource.refresh,
      );
    }
  }

  function unbind({ command }: ManagementFacade) {
    if (!userId || writeDisabled || draft) return;
    if (!window.confirm(`确认解绑命令「${command}」？该命令将不再绑定此工作流。`)) return;
    void mutation.run(
      (signal) => managementWrites.unbindFacade(workflowId, userId, { command }, signal),
      '命令已解绑',
      resource.refresh,
      resource.refresh,
    );
  }

  return (
    <section aria-label="Facade 命令绑定" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-medium">Facade 命令绑定</h3>
        <Button
          size="sm"
          variant="outline"
          disabled={writeDisabled || !!draft}
          onClick={() => open({ mode: 'bind', command: '', remark: '' })}
        >
          绑定命令
        </Button>
      </div>
      <ReadState resource={resource} />
      <WriteFeedback {...mutation} refresh={resource.refresh} reading={resource.loading} />
      {draft && (
        <form
          aria-label={binding ? '绑定命令' : '更新备注'}
          className="rounded-lg border border-border bg-muted/30 p-3"
          onSubmit={save}
        >
          <fieldset disabled={mutation.pending} className="min-w-0 space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1.5">
                <span className="block font-medium">命令</span>
                <Input
                  required
                  readOnly={!binding}
                  className="font-mono"
                  placeholder={binding ? '/your_command' : undefined}
                  value={draft.command}
                  onChange={binding ? (event) => setDraft({ ...draft, command: event.target.value }) : undefined}
                />
              </label>
              <label className="space-y-1.5">
                <span className="block font-medium">备注</span>
                <Input value={draft.remark} onChange={(event) => setDraft({ ...draft, remark: event.target.value })} />
              </label>
            </div>
            {binding && hasCommand && <p className="text-muted-foreground">此命令已绑定，请更新现有绑定的备注。</p>}
            {!binding && resource.data && !hasCommand && (
              <p className="text-muted-foreground">此命令不再绑定当前工作流。</p>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setDraft(null);
                  mutation.clear();
                }}
              >
                取消
              </Button>
              <Button size="sm" type="submit" disabled={saveDisabled}>
                {binding ? '确认绑定' : '保存备注'}
              </Button>
            </div>
          </fieldset>
        </form>
      )}
      {resource.data?.length === 0 && <Empty compact title="暂无命令绑定" />}
      <ul className="space-y-3">
        {resource.data?.map((f) => (
          <li key={f.command} className="space-y-3 rounded-lg border border-border p-3">
            <Fields
              fields={[
                ['命令', f.command],
                ['备注', f.remark],
                ['工作流', f.workflowId],
                ['Pack', f.packId],
              ]}
            />
            <div className="flex flex-wrap gap-3">
              <Button
                size="sm"
                variant="outline"
                disabled={writeDisabled || !!draft}
                onClick={() => open({ mode: 'remark', command: f.command, remark: f.remark ?? '' })}
              >
                更新备注
              </Button>
              <Button size="sm" variant="destructive" disabled={writeDisabled || !!draft} onClick={() => unbind(f)}>
                解绑命令
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ManagementFacades({ context }: PanelProps) {
  return <FacadePanel key={scopeKey(context)} context={context} />;
}
