import type { BotEditorSkill } from '@/domain/botEditor';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import type { BotEditorService } from '@/services/botWorkshop/editorReadonlyGate';
import { useCallback, type Dispatch, type SetStateAction } from 'react';
import { toast } from 'sonner';

export function useBotLocalSkillUpload(
  botId: string | null,
  setSkills: Dispatch<SetStateAction<BotEditorSkill[]>>,
  ownerId?: string,
  // 依赖注入的编辑 service(经 editorReadonlyGate 门控);默认原 service 仅为独立测试直挂兜底。
  service: BotEditorService = botEditorService,
) {
  return useCallback(
    async (files: File[]) => {
      if (!botId) throw new Error('缺少 Bot 标识');
      const skill = await service.uploadSkillFolder(botId, files, ownerId);
      setSkills((current) => [skill, ...current.filter((item) => item.id !== skill.id)]);
      toast.success('本地 Skill 已上传，请勾选后确认添加');
      return skill;
    },
    [botId, ownerId, setSkills, service],
  );
}
