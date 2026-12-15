/** 普通对话与 Bot 调试共用的懒加载 slash 命令；文件界面由各宿主选择。
 *
 * 2.0 重构：/skill 与 /mcp 均为扁平清单，数据同源于 skill-sets/resources
 * （is_active 过滤后展开），不再按能力集分组。
 */
import type { BotSessionFileView } from '@/services/workspace/botSessionFileService';
import { useBotSessionFileStore } from '@/stores/botSessionFileStore';
import type { CommandConfig, CommandItem } from '@tc-chat/ui/es/Sender';
import { Boxes, FileIcon, Zap } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { buildBotSessionCommandItems } from './botSessionCommandItems';
import type { UseBotSessionFilesResult } from './useBotSessionFiles';
import type { UseBotCapabilitiesResult } from './useBotCapabilities';

interface Options {
  /** 会话文件功能可用；桌面 Bot 为 false，不影响技能命令。 */
  enabled: boolean;
  canUseFiles: boolean;
  /** 身份、会话及 Bot 对话资格均已就绪，并且不是好友 Bot。 */
  canUseSkills: boolean;
  files: UseBotSessionFilesResult;
  capabilities: UseBotCapabilitiesResult;
  handleReference: (file: BotSessionFileView) => void;
  handleSelectSkill: (name: string) => void;
  onClear: () => void;
}

export function useBotSessionCommands({
  enabled,
  canUseFiles,
  canUseSkills,
  files,
  capabilities,
  handleReference,
  handleSelectSkill,
  onClear,
}: Options): CommandConfig {
  const [fileItems, setFileItems] = useState<CommandItem[]>([]);
  const [skillItems, setSkillItems] = useState<CommandItem[]>([]);
  const [mcpItems, setMcpItems] = useState<CommandItem[]>([]);
  const generation = useRef(0);
  const refreshFiles = files.refresh;
  // 命令展开才读取当前会话；刷新后取最新 store，避免读取旧闭包。
  const loadFiles = useCallback(async (): Promise<CommandItem[]> => {
    if (!enabled || !canUseFiles) return [];
    await refreshFiles();
    const { readyFiles } = useBotSessionFileStore.getState();
    return readyFiles.map((f) => ({
      id: `__file__${f.resourceId}`,
      name: f.displayName,
      description: '引用到输入框',
      icon: <FileIcon className="h-3.5 w-3.5 text-muted-foreground" />,
      data: { resource_id: f.resourceId, display_name: f.displayName },
      preventInsert: true,
      onSelect: () => handleReference(f),
    }));
  }, [enabled, canUseFiles, refreshFiles, handleReference]);

  const loadSkills = useCallback(async (): Promise<CommandItem[]> => {
    if (!canUseSkills) return [];
    const skills = await capabilities.loadSkills();
    return skills.map((s) => ({
      id: `__skill__${s.skillId}`,
      name: s.name,
      description: s.description || '已激活',
      icon: <Zap className="h-3.5 w-3.5 text-muted-foreground" />,
      data: { skill_id: s.skillId },
    }));
  }, [canUseSkills, capabilities.loadSkills]);

  const loadMcps = useCallback(async (): Promise<CommandItem[]> => {
    if (!canUseSkills) return [];
    const mcps = await capabilities.loadMcps();
    return mcps.map((m) => ({
      id: `__mcp__${m.serverCode}`,
      name: m.name,
      description: m.description || '已激活',
      icon: <Boxes className="h-3.5 w-3.5 text-muted-foreground" />,
      data: { server_code: m.serverCode },
    }));
  }, [canUseSkills, capabilities.loadMcps]);

  useEffect(() => {
    setFileItems([]);
    setSkillItems([]);
    setMcpItems([]);
    generation.current++;
    return () => {
      generation.current++;
    };
  }, [loadFiles, loadSkills, loadMcps]);

  // SDK 的搜索 effect 仅监听 query/open：从 `/` 进入子菜单时两者都不变，
  // 不会触发 onSearch。入口主动懒加载完整候选，子菜单交给 SDK 本地过滤。
  const openSubmenu = useCallback(
    (item: CommandItem) => {
      const isFile = item.id === '__file_entry__';
      const isSkill = item.id === '__skill_entry__';
      const isMcp = item.id === '__mcp_entry__';
      if (!isFile && !isSkill && !isMcp) return;
      const request = ++generation.current;
      const update = isFile ? setFileItems : isSkill ? setSkillItems : setMcpItems;
      update([]);
      void (isFile ? loadFiles() : isSkill ? loadSkills() : loadMcps())
        .then((items) => {
          if (generation.current === request) update(items);
        })
        .catch((error: unknown) => {
          if (generation.current === request) toast.error(error instanceof Error ? error.message : '命令资源加载失败');
        });
    },
    [loadFiles, loadSkills, loadMcps],
  );

  const commandItems = useMemo<CommandItem[]>(
    () =>
      buildBotSessionCommandItems({
        canUseFiles,
        canUseSkills,
        skillItems,
        mcpItems,
        fileItems,
        skillsLoading: capabilities.isLoadingSkills,
        mcpsLoading: capabilities.isLoadingMcps,
        filesLoading: files.isLoadingList,
        onClear,
        onSelectSkill: handleSelectSkill,
      }),
    [
      canUseFiles,
      canUseSkills,
      skillItems,
      mcpItems,
      fileItems,
      capabilities.isLoadingSkills,
      capabilities.isLoadingMcps,
      files.isLoadingList,
      onClear,
      handleSelectSkill,
    ],
  );

  const command = useMemo<CommandConfig>(
    () => ({
      categories: [
        {
          key: '__bot_commands__',
          label: '命令',
          items: commandItems,
        },
      ],
      onSelect: openSubmenu,
      format: () => '',
    }),
    [commandItems, openSubmenu],
  );

  return command;
}
