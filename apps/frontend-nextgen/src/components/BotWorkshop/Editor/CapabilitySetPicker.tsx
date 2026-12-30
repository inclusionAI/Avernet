import { Segmented } from '@/components/ui/Segmented';
import type { BotCapabilitySet, BotEditorMcp, BotEditorSkill } from '@/domain/botEditor';
import type { useBotWorkshopClis } from '@/hooks/useBotWorkshopClis';
import { CapabilityPickerModal } from './CapabilityPickerModal';
import type { CapabilityPicker, CapabilitySetManagerProps } from './capabilitySetManagerTypes';

interface CapabilitySetPickerProps {
  manager: CapabilitySetManagerProps;
  picker: CapabilityPicker;
  cli: ReturnType<typeof useBotWorkshopClis>;
  cliEditable: boolean;
  canAddMcp: boolean;
  suspended: boolean;
  onChangeKind: (set: BotCapabilitySet, kind: CapabilityPicker['kind']) => void;
  onClose: () => void;
  onViewSkill: (skill: BotEditorSkill) => void;
  onViewMcp: (mcp: BotEditorMcp) => void;
}

export function CapabilitySetPicker({
  manager,
  picker,
  cli,
  cliEditable,
  canAddMcp,
  suspended,
  onChangeKind,
  onClose,
  onViewSkill,
  onViewMcp,
}: CapabilitySetPickerProps) {
  const {
    sets,
    editable,
    marketSkills,
    marketMcps,
    mySkills,
    workshopSkills,
    skillCenterSkills,
    onLoadCandidates,
    onSkillCenterReferences,
    onSkill,
    onMcp,
    onUploadSkillFolder,
    onUploadSkillZip,
  } = manager;
  const selectedSet = sets.find((set) => set.id === picker.set.id);
  if (!selectedSet || selectedSet.isDefault) return null;
  const pickerKindSelector = !manager.hideCli && manager.cliOptions ? (
    <Segmented
      aria-label="能力类型"
      value={picker.kind}
      options={[
        { value: 'skill', label: 'Skill' },
        ...(canAddMcp ? [{ value: 'mcp' as const, label: 'MCP' }] : []),
        { value: 'cli', label: 'CLI' },
      ]}
      className="w-fit"
      onChange={(kind) => {
        if (!cli.busy && kind !== picker.kind) onChangeKind(selectedSet, kind);
      }}
    />
  ) : undefined;
  return picker.kind === 'cli' ? (
    <CapabilityPickerModal
      kind="cli"
      open
      editable={cliEditable}
      kindSelector={pickerKindSelector}
      existingIds={(cli.members[selectedSet.id] ?? selectedSet.clis).map((item) => item.code)}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      onAdd={(item) => cli.setMembership(selectedSet.id, item.code, true)}
    />
  ) : (
    <CapabilityPickerModal
      key={picker.kind}
      kind={picker.kind}
      kindSelector={pickerKindSelector}
      open={!suspended}
      marketItems={picker.kind === 'skill' ? marketSkills : marketMcps}
      skillCenterItems={picker.kind === 'skill' ? skillCenterSkills : []}
      workshopItems={picker.kind === 'skill' ? workshopSkills : []}
      myItems={picker.kind === 'skill' ? mySkills : []}
      existingIds={
        picker.kind === 'skill'
          ? selectedSet.skills.map((item) => item.id)
          : selectedSet.mcps.map((item) => item.serverCode)
      }
      loading={manager.candidatesLoading}
      mcpHasMore={manager.mcpCandidatesHasMore === true}
      onSearchMcp={(source, keyword, page) => onLoadCandidates('mcp', { source, keyword, page })}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      onViewSkill={onViewSkill}
      onViewMcp={onViewMcp}
      onConfirm={async (ids, source) => {
        if (picker.kind === 'skill' && source === 'skillcenter-market') {
          await onSkillCenterReferences(selectedSet.id, ids);
          return;
        }
        await Promise.all(
          ids.map((id) =>
            picker.kind === 'skill' ? onSkill(selectedSet.id, id, true) : onMcp(selectedSet.id, id, true),
          ),
        );
      }}
      onUploadFolder={picker.kind === 'skill' ? onUploadSkillFolder : undefined}
      onUploadZip={picker.kind === 'skill' ? onUploadSkillZip : undefined}
      onLocalToggle={picker.kind === 'skill' ? manager.onLocalToggle : undefined}
      onLocalDelete={picker.kind === 'skill' ? manager.onLocalDelete : undefined}
      onLocalUpload={picker.kind === 'skill' ? manager.onLocalUpload : undefined}
      editable={editable}
    />
  );
}
