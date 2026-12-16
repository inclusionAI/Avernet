/** 普通对话与 Bot 调试共用的懒加载 slash 命令；文件界面由各宿主选择。 */
import type { BotSessionFileView } from '@/services/workspace/botSessionFileService';
import { useBotSessionFileStore } from '@/stores/botSessionFileStore';
import type { CommandConfig, CommandItem } from '@tc-chat/ui/es/Sender';
import { FileIcon } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { buildBotSessionCommandItems } from './botSessionCommandItems';
import type { UseBotSessionFilesResult } from './useBotSessionFiles';
import type { UseBotSkillsResult } from './useBotSkills';
import type { CommandKind, useBotCommandChips } from './useBotCommandChips';
import type { useBotCommandResources } from './useBotCommandResources';

interface Options {
  /** 会话文件功能可用；桌面 Bot 为 false，不影响技能命令。 */
  enabled: boolean;
  canUseFiles: boolean;
  /** 身份、会话及 Bot 对话资格均已就绪，并且不是好友 Bot。 */
  canUseSkills: boolean;
  files: UseBotSessionFilesResult;
  skillsState: UseBotSkillsResult;
  handleReference: (file: BotSessionFileView) => void;
  select: ReturnType<typeof useBotCommandChips>['select'];
  loadResources: ReturnType<typeof useBotCommandResources>;
  onClear: () => void;
}

export function useBotSessionCommands({
  enabled,
  canUseFiles,
  canUseSkills,
  files,
  skillsState,
  handleReference,
  select, loadResources,
  onClear,
}: Options): CommandConfig {
  const [fileItems, setFileItems] = useState<CommandItem[]>([]);
  const [submenu, setSubmenu] = useState<{ kind: CommandKind; items: CommandItem[]; loading: boolean; error?: string }>();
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

  const loadSkills = skillsState.loadSkills;
  useEffect(() => {
    setFileItems([]);
    setSubmenu(undefined);
    return () => { generation.current++; };
  }, [loadFiles, loadSkills, loadResources]);

  // SDK 在当前候选中搜索，进入子菜单时主动加载，避免空查询不触发 onSearch。
  const openSubmenu = useCallback(async (item: CommandItem) => {
    const request = ++generation.current;
    const kind = item.name;
    try {
      if (item.id === '__file_entry__') {
        setFileItems([]);
        const items = await loadFiles();
        if (generation.current === request) setFileItems(items);
        return;
      }
      if (!canUseSkills || (kind !== 'skill' && kind !== 'mcp' && kind !== 'cli')) return;
      setSubmenu({ kind, loading: true, items: [] });
      const resources: { key: string; name: string; description?: string; disabled?: boolean }[] = kind === 'skill'
        ? (await loadSkills({ forceRefresh: true })).map((s) => ({
            key: s.skillId, name: s.name, description: s.active ? s.description : '未激活', disabled: !s.active,
          }))
        : await loadResources(kind);
      if (generation.current !== request) return;
      const items = resources.map(({ key, name, description, disabled }) => ({
        id: `__${kind}__${key}`, name, description, disabled, preventInsert: true,
      }));
      setSubmenu({ kind, items, loading: false });
    } catch (error) {
      if (generation.current !== request) return;
      const msg = error instanceof Error ? error.message : '命令资源加载失败';
      if (kind === 'skill' || kind === 'mcp' || kind === 'cli') {
        setSubmenu({ kind, items: [], loading: false, error: msg });
      } else {
        setSubmenu(undefined);
      }
      toast.error(msg);
    }
  }, [canUseSkills, loadFiles, loadSkills, loadResources]);

  const commandItems = useMemo(() => buildBotSessionCommandItems({
    canUseFiles, canUseSkills, submenu, skillsError: skillsState.error, fileItems, filesLoading: files.isLoadingList, onClear, select,
  }), [canUseFiles, canUseSkills, submenu, skillsState.error, fileItems, files.isLoadingList, onClear, select]);

  const command = useMemo<CommandConfig>(
    () => ({
      categories: [
        {
          key: '__bot_commands__',
          label: '命令',
          items: commandItems,
        },
      ],
      onSelect: (item) => { void openSubmenu(item); },
      format: () => '',
    }),
    [commandItems, openSubmenu],
  );

  return command;
}
