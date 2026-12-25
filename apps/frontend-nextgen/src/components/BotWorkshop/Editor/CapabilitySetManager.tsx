import { getCapabilities } from '@/capabilities';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Empty } from '@/components/ui/Empty';
import { Switch } from '@/components/ui/Switch';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { BotCapabilitySet, BotEditorMcp, BotEditorSkill } from '@/domain/botEditor';
import { useBotWorkshopClis } from '@/hooks/useBotWorkshopClis';
import { useCapabilitySetExpansion } from '@/hooks/useCapabilitySetExpansion';
import type { CapabilityDetailTarget } from '@/services/botWorkshop/botCapabilityDetailService';
import { safeReportError } from '@/utils/errorToast';
import { ChevronDown, ChevronRight, Loader2, Plus, Trash2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { CapabilityDetailDrawer } from './CapabilityDetailDrawer';
import { CapabilityMembers } from './CapabilityMembers';
import { CapabilitySetPicker } from './CapabilitySetPicker';
import { CreateCapabilitySetModal } from './CreateCapabilitySetModal';
import type { CapabilityPicker, CapabilitySetManagerProps } from './capabilitySetManagerTypes';
export type { CapabilitySetManagerProps } from './capabilitySetManagerTypes';

export function CapabilitySetManager(props: CapabilitySetManagerProps) {
  const { sets, editable, compact, onCreate, onDelete, onActive, onSkill, onMcp, onLoadCandidates } = props;
  const { hideCli } = props;
  const cliOptions = hideCli ? undefined : props.cliOptions;
  const expansion = useCapabilitySetExpansion(sets, props.botId, props.authenticatedUserId, props.ownerId);
  const cli = useBotWorkshopClis(
    cliOptions ? props.botId : undefined,
    props.ownerId,
    sets,
    Boolean(cliOptions?.serviceBot),
  );
  const cliStates = useMemo(() => new Map(cli.states.map((item) => [item.code, item])), [cli.states]);
  const listedClis = new Set(sets.flatMap((set) => (cli.members[set.id] ?? set.clis).map((item) => item.code)));
  const ungroupedDeliveries = cli.states.filter(
    (item) =>
      !item.legacyRuntime &&
      item.status &&
      !listedClis.has(item.code) &&
      !cli.pendingCliCodes.has(item.code) &&
      (item.desired !== false || item.status === 'failed' || item.status === 'cancelled'),
  );
  const [updatingCliIdentity, setUpdatingCliIdentity] = useState<string>();
  const retryCli = (code: string) => void cli.retry(code).catch(safeReportError);
  const updateCliIdentity = async (code: string, identity: 'owner' | 'caller') => {
    setUpdatingCliIdentity(code);
    try {
      await cli.updateCallType(code, identity);
    } catch (error) {
      safeReportError(error);
    } finally {
      setUpdatingCliIdentity(undefined);
    }
  };
  const [createOpen, setCreateOpen] = useState(false);
  const [picker, setPicker] = useState<CapabilityPicker>();
  const [pickerSuspendedForDetail, setPickerSuspendedForDetail] = useState(false);
  const [detailTarget, setDetailTarget] = useState<CapabilityDetailTarget>();
  const canAddMcp = getCapabilities().getBotMcpPickerEnabled().value;
  const cliEditable = Boolean(cliOptions && props.botId && editable && !cli.busy);
  const canUseCliState = !cli.stateError;
  const openPicker = (set: BotCapabilitySet, kind: CapabilityPicker['kind']) => {
    setPickerSuspendedForDetail(false);
    setPicker({ set, kind });
    if (kind === 'skill') void onLoadCandidates(kind);
    // MCP 候选清缓存：候选常驻页面级 hook，防抖空窗里会闪上一会话的旧列表，
    // 重开时同步清空并先行置 loading，弹窗挂载后必有新搜索接续。
    else if (kind === 'mcp') props.onResetMcpCandidates?.();
  };
  const viewPickerSkill = (skill: BotEditorSkill) => {
    if (skill.source === 'local') {
      setPickerSuspendedForDetail(true);
      setDetailTarget({ kind: 'skill', id: skill.id, name: skill.name });
      return;
    }
    const url = getCapabilities().getBotSkillPickerDetailUrl(skill).value;
    if (url) window.open(url, '_blank', 'noopener,noreferrer');
  };
  // MCP 卡片外链与 Skill 同构：MCP 无本地详情抽屉形态，仅外部详情页一种去向。
  const viewPickerMcp = (mcp: BotEditorMcp) => {
    const url = getCapabilities().getBotMcpPickerDetailUrl(mcp).value;
    if (url) window.open(url, '_blank', 'noopener,noreferrer');
  };

  return (
    <div className="flex min-h-full flex-col bg-background">
      <div className="flex h-14 shrink-0 items-center justify-between gap-4 border-b border-divider bg-card px-8 lg:px-10">
        <div className="min-w-0">
          <h2 className="m-0 truncate text-sm font-semibold">能力集管理</h2>
          <p className="m-0 mt-0.5 truncate text-xs text-muted-foreground">
            {hideCli ? '按能力集组织 Bot 引用的 Skill 与 MCP。' : '按能力集组织 Bot 引用的 Skill、MCP 与 CLI。'}
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          disabled={!editable}
          leftIcon={<Plus className="size-4" />}
          onClick={() => setCreateOpen(true)}
        >
          新建
        </Button>
      </div>
      <div className="app-scrollbar flex-1 overflow-y-auto">
        {!hideCli && (cli.memberError || cli.stateError) && (
          <div className="flex items-center gap-2 px-8 pt-4 lg:px-10">
            <p role="alert" className="text-sm text-destructive">
              {cli.memberError && '部分能力集 CLI 加载失败。'}
              {cli.stateError === 'engine_outdated'
                ? '当前 Bot 引擎版本过旧，暂不支持 CLI 管理，请重启或升级引擎后重试。'
                : cli.stateError === 'engine_unsupported'
                  ? '当前 Bot 引擎不支持 CLI 管理。'
                  : cli.stateError
                    ? 'CLI 装机状态加载失败。'
                    : null}
            </p>
            {/* 引擎类型决定不支持时重载永远不会恢复，不给「重新加载 CLI」按钮； */}
            {/* 版本过旧(重启/升级可恢复)与普通失败保持原有重载入口。 */}
            {(cli.memberError || cli.stateError !== 'engine_unsupported') && (
              <Button size="sm" variant="outline" onClick={cli.reload}>
                重新加载 CLI
              </Button>
            )}
          </div>
        )}
        {sets.length ? (
          // 稿面(artboard-047/061/062):能力集容器不带边框底色、与 header 同列对齐(px-8 lg:px-10)，
          // 仅靠组间距分组；标题行左侧零内边距，使能力集标题与「能力集管理」文字严格左对齐。
          <div className="w-full space-y-4 px-8 py-5 lg:px-10">
            {sets.map((set) => {
              const open = expansion.isExpanded(set);
              const members = cli.members[set.id] ?? set.clis;
              const showCliSection = !hideCli && (Boolean(cliOptions) || members.length > 0);
              const displayName = set.isDefault ? '默认能力集' : set.name;
              return (
                <section key={set.id}>
                  <div className="group flex items-center gap-2">
                    <Button
                      variant="ghost"
                      aria-expanded={open}
                      className="h-auto min-w-0 flex-1 items-start justify-start px-0 py-0 text-left"
                      onClick={() => expansion.toggle(set)}
                    >
                      <span className="min-w-0">
                        <span className="flex items-center gap-2">
                          <span className="truncate text-sm font-semibold">{displayName}</span>
                          {!set.active ? <Badge>已禁用</Badge> : null}
                          {set.isDefault ? <Badge tone="primary">系统默认</Badge> : null}
                          {/* 展开收起图标跟在标题右侧(稿面 12×12 箭标)，不再占据行首。 */}
                          {open ? (
                            <ChevronDown className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                          ) : (
                            <ChevronRight className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                          )}
                        </span>
                        <span className="mt-1 block text-xs font-normal text-muted-foreground">
                          {set.skills.length} Skill · {set.mcps.length} MCP
                          {showCliSection ? ` · ${members.length} CLI` : null}
                        </span>
                      </span>
                    </Button>
                    {set.isDefault ? (
                      <TooltipProvider delayDuration={0}>
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <span data-testid="default-capability-set-switch" className="inline-flex" tabIndex={0}>
                              <Switch checked disabled aria-label="默认能力集不可禁用" />
                            </span>
                          </TooltipTrigger>
                          <TooltipContent>默认能力集不可禁用</TooltipContent>
                        </Tooltip>
                      </TooltipProvider>
                    ) : (
                      <div className="flex items-center gap-2">
                        {props.pendingSkillSetToggle?.id === set.id ? (
                          <span role="status" className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                            <Loader2 className="size-3.5 animate-spin" aria-hidden />
                            {props.pendingSkillSetToggle.slow
                              ? `${props.pendingSkillSetToggle.active ? '启用' : '停用'}耗时较长，仍在等待结果…`
                              : `正在${props.pendingSkillSetToggle.active ? '启用' : '停用'}…`}
                          </span>
                        ) : null}
                        <Switch
                          checked={set.active}
                          loading={Boolean(props.pendingSkillSetToggle)}
                          disabled={!editable}
                          aria-label={`${set.active ? '停用' : '启用'}${displayName}`}
                          onCheckedChange={(value) => void onActive(set, value)}
                        />
                      </div>
                    )}
                    {!set.isDefault ? (
                      <ConfirmDialog
                        title="确认删除该能力集？"
                        description={`删除「${displayName}」会移除其中的能力引用，且无法恢复。`}
                        confirmVariant="destructive"
                        disabled={!editable || set.active}
                        onConfirm={() => onDelete(set.id)}
                      >
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`删除${displayName}`}
                          leftIcon={<Trash2 className="size-4" />}
                        />
                      </ConfirmDialog>
                    ) : null}
                  </div>
                  {open ? (
                    <div className="mt-5 space-y-5">
                      <CapabilityMembers
                        kind="skill"
                        items={set.skills}
                        compact={compact}
                        onDetail={props.botId ? (id, name) => setDetailTarget({ kind: 'skill', id, name }) : undefined}
                        editable={editable}
                        onAdd={set.isDefault ? undefined : () => openPicker(set, 'skill')}
                        onRemove={(id) => onSkill(set.id, id, false)}
                      />
                      <CapabilityMembers
                        kind="mcp"
                        items={set.mcps}
                        compact={compact}
                        onDetail={props.botId ? (id, name) => setDetailTarget({ kind: 'mcp', id, name }) : undefined}
                        editable={editable}
                        identities={props.mcpCallTypes}
                        identityEditable={props.callerContextEditable}
                        identityDisabledReason={props.mcpIdentityDisabledReason}
                        updatingIdentityId={props.updatingCallType}
                        onIdentity={props.onMcpCallType}
                        onAdd={set.isDefault || !canAddMcp ? undefined : () => openPicker(set, 'mcp')}
                        onRemove={(id) => onMcp(set.id, id, false)}
                      />
                      {showCliSection ? (
                        <CapabilityMembers
                          kind="cli"
                          items={members}
                          compact={compact}
                          editable={cliEditable}
                          cliStates={cliStates}
                          cliIdentity={
                            cliOptions?.serviceBot === false ? 'fixed-owner' : set.active && cliOptions ? 'service' : undefined
                          }
                          identityEditable={props.callerContextEditable && canUseCliState}
                          identityDisabledReason="需要当前草稿的编辑权限和编辑锁才能切换 CLI 调用身份"
                          updatingIdentityId={updatingCliIdentity}
                          onIdentity={updateCliIdentity}
                          onAdd={set.isDefault || !cliOptions ? undefined : () => openPicker(set, 'cli')}
                          onRemove={
                            cliOptions
                              ? (code) =>
                                  cli.setMembership(set.id, code, false).catch((error) => {
                                    safeReportError(error);
                                    throw error;
                                  })
                              : undefined
                          }
                          excludeCli={set.isDefault}
                          onRetryCli={canUseCliState ? retryCli : undefined}
                        />
                      ) : null}
                    </div>
                  ) : null}
                </section>
              );
            })}
          </div>
        ) : (
          <Empty title="暂无能力集" description="新建能力集后，可从市场或能力工坊引用能力。" />
        )}
        {!hideCli && ungroupedDeliveries.length > 0 && (
          <section aria-label="其他 CLI 交付" className="px-8 py-4 lg:px-10">
            <CapabilityMembers
              kind="cli"
              title="其他 CLI 交付"
              items={ungroupedDeliveries}
              compact={compact}
              editable={cliEditable}
              cliStates={cliStates}
              onRetryCli={canUseCliState ? retryCli : undefined}
            />
          </section>
        )}
      </div>
      <CapabilityDetailDrawer
        editable={editable && !pickerSuspendedForDetail}
        botId={props.botId}
        ownerId={props.ownerId}
        target={detailTarget}
        onClose={() => {
          setDetailTarget(undefined);
          setPickerSuspendedForDetail(false);
        }}
      />
      <CreateCapabilitySetModal open={createOpen} onOpenChange={setCreateOpen} onCreate={onCreate} />
      {picker && (
        <CapabilitySetPicker
          manager={props}
          picker={picker}
          cli={cli}
          cliEditable={cliEditable}
          canAddMcp={canAddMcp}
          suspended={pickerSuspendedForDetail}
          onChangeKind={openPicker}
          onViewSkill={viewPickerSkill}
          onViewMcp={viewPickerMcp}
          onClose={() => {
            setPicker(undefined);
            setPickerSuspendedForDetail(false);
          }}
        />
      )}
    </div>
  );
}
