import { Modal, ModalContent } from '@/components/ui/Modal';
import { resolveAuthenticatedDisplayName } from '@/domain/userIdentity';
import { GROUP_CREATE_VIA_EXECUTE } from '@/services/workspace/groupCreateConfig';
import { cn } from '@/utils/cn';
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useAllAvailableBots } from '../../hooks/useAllAvailableBots';
import { useCollaborationTemplates } from '../../hooks/useCollaborationTemplates';
import { useCreateGroup } from '../../hooks/useCreateGroup';
import { useGroupCollaborationPicker } from '../../hooks/useGroupCollaborationPicker';
import { useParticipantBinding } from '../../hooks/useParticipantBinding';
import { useServiceBotRouting } from '../../hooks/useServiceBotRouting';
import { BindingSlot, YamlValidateButton } from './BindingSlot';
import { CollaborationFlowAside } from './CollaborationFlowAside';
import { CollaborationTemplatePicker } from './CollaborationTemplatePicker';
import { CreateGroupFooter } from './CreateGroupFooter';
import { CreateGroupHeader } from './CreateGroupHeader';
import { CreateGroupHumanNotifyMode, useCreateGroupHumanNotifyMode } from './CreateGroupHumanNotifyMode';
import type { CreateGroupModalProps } from './CreateGroupModal.types';
import { CreateGroupViewScope, useCreateGroupViewScope } from './CreateGroupViewScope';
import { GroupConfigFields, type GroupStrategyKind } from './GroupConfigFields';
import type { GroupLeaderOption } from './GroupLeaderSelect';
import { formatAutoGroupName } from './groupNaming';
import { GroupParticipantPicker } from './GroupParticipantPicker';
import { useGoalAutoSelect } from './useGoalAutoSelect';

export type { CreateGroupModalProps } from './CreateGroupModal.types';

function CreateGroupForm({
  open,
  activeIdentity,
  authenticatedUserId,
  authenticatedUserName,
  onClose,
  onCreated,
}: CreateGroupModalProps) {
  const { run, friendlyError, creating, clearError } = useCreateGroup();
  const { viewScope, changeViewScope, applyViewScope } = useCreateGroupViewScope(open, clearError);
  const humanNotify = useCreateGroupHumanNotifyMode(open, clearError);
  // 旧身份的提交可能在切换后才完成，不能影响新弹窗。
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const picker = useGroupCollaborationPicker(activeIdentity?.id, open, activeIdentity?.kind === 'user', activeIdentity?.kind);
  const [kind, setKind] = useState<GroupStrategyKind>('free_chat');
  const [name, setName] = useState('');
  const [context, setContext] = useState('');
  const [botUuids, setBotUuids] = useState<string[]>([]);
  const [deliveryPolicy, setDeliveryPolicy] = useState<'send_to_driver' | 'inject_observers'>('send_to_driver');
  const [definitionYaml, setDefinitionYaml] = useState('');
  const [driverBotId, setDriverBotId] = useState('');
  const [managerBotId, setManagerBotId] = useState('');
  const [enableTaskExecute, setEnableTaskExecute] = useState(GROUP_CREATE_VIA_EXECUTE);
  const wasOpenRef = useRef(false);
  const goalAutoSelect = useGoalAutoSelect(picker, setBotUuids);
  const supportsStateMachine = activeIdentity?.kind === 'bot';
  const activeIdentityDisplayName = activeIdentity
    ? resolveAuthenticatedDisplayName(
        { id: activeIdentity.id, kind: activeIdentity.kind, name: activeIdentity.displayName },
        authenticatedUserId ? { userId: authenticatedUserId, name: authenticatedUserName } : null,
      )
    : '';
  const templates = useCollaborationTemplates(open && kind === 'task_dag', (yaml) => {
    setDefinitionYaml(yaml);
  });
  const { reset: resetTemplates } = templates;
  const binding = useParticipantBinding(kind === 'task_dag');

  const allAvailableBots = useAllAvailableBots(activeIdentity, picker);
  const selectedBots = useMemo(
    () => allAvailableBots.filter((bot) => botUuids.includes(bot.id)),
    [allAvailableBots, botUuids],
  );

  const leaderOptions = useMemo<GroupLeaderOption[]>(() => {
    return selectedBots.map((bot) => ({
      ...bot,
      current: activeIdentity?.kind === 'bot' && bot.id === activeIdentity.id,
    }));
  }, [activeIdentity, selectedBots]);

  const allBotName = (botId: string) => allAvailableBots.find((b) => b.id === botId)?.name ?? botId;
  const boundBotIds = Array.from(new Set(Object.values(binding.participantBindings).filter(Boolean)));
  const participantBotIds = kind === 'task_dag' ? boundBotIds : botUuids;
  const routing = useServiceBotRouting(participantBotIds, open);
  const activeRoleBotId = binding.participantBindings[binding.activeParticipantKey] ?? '';
  const boundBotOptions = boundBotIds.map(
    (id) => allAvailableBots.find((bot) => bot.id === id) ?? { id, name: allBotName(id) },
  );
  const activeRoleBotOption = boundBotOptions.filter((bot) => bot.id === activeRoleBotId);

  useEffect(() => {
    const opening = open && !wasOpenRef.current;
    wasOpenRef.current = open;
    if (!opening) return;

    setKind('free_chat');
    setName('');
    setContext('');
    setBotUuids(activeIdentity?.kind === 'bot' ? [activeIdentity.id] : []);
    setDeliveryPolicy('send_to_driver');
    setDefinitionYaml('');
    setDriverBotId(activeIdentity?.kind === 'bot' ? activeIdentity.id : '');
    setManagerBotId('');
    setEnableTaskExecute(GROUP_CREATE_VIA_EXECUTE);
    resetTemplates();
    binding.reset();
    goalAutoSelect.reset();
  }, [activeIdentity?.id, activeIdentity?.kind, open, resetTemplates, binding.reset]);

  const toggleBot = (id: string) => {
    clearError();
    if (kind === 'task_dag') {
      const activeKey = binding.activeParticipantKey;
      if (!activeKey) return;
      if (binding.participantBindings[activeKey] === id) {
        binding.handleUnbind(activeKey);
      } else {
        binding.handleBind(activeKey, id);
      }
      return;
    }
    if (activeIdentity?.kind === 'bot' && id === activeIdentity.id) return;
    if (botUuids.includes(id)) {
      goalAutoSelect.recordCancel(id);
      setBotUuids((prev) => prev.filter((x) => x !== id));
    } else {
      goalAutoSelect.clearCancel(id);
      setBotUuids((prev) => [...prev, id]);
    }
    if (driverBotId === id) setDriverBotId(activeIdentity?.kind === 'bot' ? activeIdentity.id : '');
    if (managerBotId === id) setManagerBotId('');
  };
  const switchKind = (next: GroupStrategyKind) => {
    clearError();
    setKind(next);
    if (next === 'free_chat') {
      setDriverBotId(activeIdentity?.kind === 'bot' ? activeIdentity.id : '');
    } else {
      setDriverBotId('');
    }
    if (next !== 'task_master_slave') setManagerBotId('');
  };
  const setField = (setter: (value: string) => void) => (value: string) => {
    clearError();
    setter(value);
  };
  const hasParticipants =
    kind === 'task_dag' ? Object.values(binding.participantBindings).some(Boolean) : botUuids.length > 0;
  const hasLeader = kind === 'task_dag' ? true : kind === 'free_chat' ? Boolean(driverBotId) : Boolean(managerBotId);
  const canSubmit = hasParticipants && hasLeader && binding.canSubmitTaskDag && routing.ready;
  const viaExecute = kind === 'task_dag' && enableTaskExecute;
  const humanNotifySlot = viaExecute ? null : <CreateGroupHumanNotifyMode {...humanNotify} />;
  const bindingSlot: ReactNode = (
    <BindingSlot visible={kind === 'task_dag' && supportsStateMachine} binding={binding}
      botNameResolver={allBotName} summaryAction={humanNotifySlot} />
  );
  const showFlowAside = kind === 'task_dag' && binding.yamlValidation.isValidated;
  const yamlValidationError = kind === 'task_dag' ? binding.yamlValidation.validationError : undefined;

  const templateSlot: ReactNode =
    kind === 'task_dag' && supportsStateMachine ? (
      <CollaborationTemplatePicker
        mode={templates.mode}
        templates={templates.templates}
        selectedTemplateId={templates.selectedTemplateId}
        selectedTemplate={templates.selectedTemplate}
        loadingTemplates={templates.loadingTemplates}
        loadingYaml={templates.loadingYaml}
        tagLabel={templates.tagLabel}
        onModeChange={templates.setMode}
        onSelect={templates.selectTemplate}
        action={<YamlValidateButton yaml={definitionYaml} binding={binding} />}
      />
    ) : null;

  const handleSubmit = async () => {
    if (!canSubmit || creating) return;
    const currentHuman =
      activeIdentity?.kind === 'user' && activeIdentity.id && activeIdentity.id !== 'me' ? activeIdentity.id : null;
    let effectiveLeader: string;
    let memberIds: string[];
    if (kind === 'task_dag') {
      effectiveLeader = boundBotIds[0] ?? '';
      memberIds = [currentHuman, ...boundBotIds].filter((id): id is string => Boolean(id));
    } else {
      effectiveLeader = kind === 'task_master_slave' ? managerBotId : driverBotId;
      memberIds = [currentHuman, effectiveLeader, ...botUuids].filter((id): id is string => Boolean(id));
    }
    const participantIds = Array.from(new Set(memberIds));
    const participantName = (id: string) => (id === activeIdentity?.id ? activeIdentityDisplayName : allBotName(id));
    const participantBindingsArr = Object.entries(binding.participantBindings)
      .filter(([, botId]) => Boolean(botId))
      .map(([binding, botId]) => ({ binding, actor_ids: [botId] }));
    const res = await run(
      {
        name: name.trim() || formatAutoGroupName(participantIds, effectiveLeader, kind === 'task_dag', participantName),
        strategy: kind === 'free_chat' ? 'chat' : kind === 'task_master_slave' ? 'manager_worker' : 'state_machine',
        deliveryPolicy,
        ...(!viaExecute ? { humanMentionNotifyMode: humanNotify.value } : {}),
        definitionYaml,
        driverBotUuid: effectiveLeader,
        originator: activeIdentity?.id ?? '',
        participants: routing.applyTags(applyViewScope(participantIds, currentHuman)),
        context: context.trim() || undefined,
        participantBindings: kind === 'task_dag' ? participantBindingsArr : undefined,
      },
      { viaExecute: enableTaskExecute },
    );
    if (mounted.current && res.ok) onCreated(res.data);
  };

  return (
    <Modal open={open} onOpenChange={(next) => !next && onClose()}>
      <ModalContent
        size="lg"
        closeLabel="关闭发起协作弹窗"
        className={cn(
          'h-dvh max-h-dvh w-full max-w-[720px] min-w-0 grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden rounded-none border-0 p-0 sm:h-[min(900px,calc(100dvh-3rem))] sm:w-[calc(100vw-3rem)] sm:rounded-2xl sm:border',
          showFlowAside && 'xl:max-w-[1320px] xl:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]',
        )}
      >
        <CreateGroupHeader />
        <div className="col-start-1 row-start-2 flex min-h-0 min-w-0 max-w-full overflow-hidden">
          <div
            data-testid="create-group-modal-body"
            onScroll={({ currentTarget: el }) => { if (el.scrollHeight - el.scrollTop - el.clientHeight < 80 && (kind !== 'task_dag' || showFlowAside)) picker.loadMore(); }}
            className={cn(
              'app-scrollbar flex h-full min-h-0 min-w-0 max-w-full flex-1 flex-col gap-6 overflow-x-hidden overflow-y-auto overscroll-contain px-4 py-5 sm:px-7 sm:py-6 [&>*]:shrink-0',
            )}
          >
            <GroupConfigFields
              kind={kind}
              name={name}
              context={context}
              driverBotId={driverBotId}
              managerBotId={managerBotId}
              deliveryPolicy={deliveryPolicy}
              definitionYaml={definitionYaml}
              yamlValidated={kind === 'task_dag' && binding.yamlValidation.isValidated}
              leaderOptions={leaderOptions}
              supportsStateMachine={supportsStateMachine}
              viaExecute={enableTaskExecute}
              onViaExecuteChange={(value) => {
                clearError();
                setEnableTaskExecute(value);
              }}
              templateSlot={templateSlot}
              bindingSlot={bindingSlot}
              humanNotifySlot={humanNotifySlot}
              onKindChange={switchKind}
              onNameChange={setField(setName)}
              onContextChange={setField(setContext)}
              canRecommend={Boolean(context.trim())}
              onRecommend={() => picker.recommendByGoal(context.trim())}
              onDriverChange={setField(setDriverBotId)}
              onManagerChange={setField(setManagerBotId)}
              onDeliveryChange={setDeliveryPolicy}
              onYamlChange={(value) => {
                clearError();
                setDefinitionYaml(value);
                binding.yamlValidation.invalidate();
              }}
            />
            <CreateGroupViewScope activeIdentity={activeIdentity} value={viewScope} onChange={changeViewScope} />
            {(kind !== 'task_dag' || binding.yamlValidation.isValidated) && (
              <GroupParticipantPicker
                picker={picker}
                selectedIds={kind === 'task_dag' ? (activeRoleBotId ? [activeRoleBotId] : []) : botUuids}
                selectedOptions={kind === 'task_dag' ? activeRoleBotOption : selectedBots}
                showMineTab={activeIdentity?.kind === 'user'}
                onToggle={toggleBot}
                excludeId={kind === 'task_dag' ? null : activeIdentity?.id}
                prependBot={
                  kind === 'task_dag' && activeIdentity?.kind === 'bot'
                    ? { id: activeIdentity.id, name: activeIdentity.displayName, avatarUrl: activeIdentity.avatarUrl }
                    : null
                }
                activeRoleName={kind === 'task_dag' ? binding.yamlValidation.participantDefinitions.find((role) => role.key === binding.activeParticipantKey)?.displayName || binding.activeParticipantKey : undefined}
                listViewportClassName="max-h-none overflow-visible"
                routing={routing}
                additionalRoutingOptions={kind === 'task_dag' ? boundBotOptions : undefined}
              />
            )}
            {friendlyError && (
              <p className="rounded-lg bg-destructive/10 px-3 py-2 text-xs text-destructive">{friendlyError}</p>
            )}
          </div>
        </div>
        {showFlowAside && <CollaborationFlowAside leaderOptions={allAvailableBots} binding={binding} />}

        <CreateGroupFooter
          yamlValidationError={yamlValidationError}
          creating={creating}
          canSubmit={canSubmit}
          onClose={onClose}
          onSubmit={handleSubmit}
        />
      </ModalContent>
    </Modal>
  );
}

export function CreateGroupModal(props: CreateGroupModalProps) {
  const { activeIdentity, open, onClose } = props;
  // 身份首次加载前不接收输入，避免加载完成时重建表单丢失草稿。
  if (!activeIdentity) {
    return (
      <Modal open={open} onOpenChange={(next) => !next && onClose()}>
        <ModalContent size="sm" closeLabel="关闭发起协作弹窗">
          <CreateGroupHeader />
          <p role="status" className="text-sm text-muted-foreground">
            当前身份尚未就绪，请稍候。若仍未加载，请刷新页面重试。
          </p>
        </ModalContent>
      </Modal>
    );
  }
  return <CreateGroupForm {...props} key={`${activeIdentity.kind}:${activeIdentity.id}`} />;
}

export default CreateGroupModal;
