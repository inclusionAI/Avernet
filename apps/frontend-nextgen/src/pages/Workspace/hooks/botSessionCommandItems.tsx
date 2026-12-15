/** 单聊输入框 /命令面板的命令项装配。
 *
 * 2.0 重构：用户侧不再透出能力集概念，/skill 与 /mcp 分别把「全部已激活能力集内」
 * 的同类对象展开为扁平子面板（数据源 = skill-sets/resources，is_active 过滤）。
 * `/cli` 为预留入口，本期不实现、不暴露。
 */
import type { CommandItem } from '@tc-chat/ui/es/Sender';
import { Boxes, Eraser, FileIcon, Zap } from 'lucide-react';

export interface BuildBotSessionCommandItemsParams {
  canUseFiles: boolean;
  /** 好友 Bot 不开放 skill / mcp 命令（好友场景由独立需求承接）。 */
  canUseSkills: boolean;
  skillItems: CommandItem[];
  mcpItems: CommandItem[];
  /** 宿主在进入子面板时刷新，SDK 在当前候选中本地过滤。 */
  fileItems: CommandItem[];
  skillsLoading: boolean;
  mcpsLoading: boolean;
  filesLoading: boolean;
  onClear: () => void;
  onSelectSkill: (skillName: string) => void;
}

/** /skill、/mcp（扁平二级面板）+ /file（引用会话文件）+ /clear（清空上下文）。 */
export function buildBotSessionCommandItems({
  canUseFiles,
  canUseSkills,
  skillItems,
  mcpItems,
  fileItems,
  skillsLoading,
  mcpsLoading,
  filesLoading,
  onClear,
  onSelectSkill,
}: BuildBotSessionCommandItemsParams): CommandItem[] {
  const skillCommand: CommandItem = {
    id: '__skill_entry__',
    name: 'skill',
    description: '唤起技能面板',
    icon: <Zap className="h-3.5 w-3.5 text-muted-foreground" />,
    preventInsert: true,
    subConfig: {
      label: '技能',
      categories: [
        {
          key: '__skill_list__',
          label: '技能',
          icon: <Zap className="h-3.5 w-3.5" />,
          items: skillItems,
          emptyText: skillsLoading ? '加载中…' : '暂无可用技能',
        },
      ],
      onSelect: (item) => {
        if (item.name) onSelectSkill(item.name);
      },
      format: (item) => `/${item.name}`,
    },
  };
  // MCP 与 Skill 同为「已激活能力」，但落地动作为「使用 <名称>」而非斜杠补全。
  const mcpCommand: CommandItem = {
    id: '__mcp_entry__',
    name: 'mcp',
    description: '唤起 MCP 面板',
    icon: <Boxes className="h-3.5 w-3.5 text-muted-foreground" />,
    preventInsert: true,
    subConfig: {
      label: 'MCP',
      categories: [
        {
          key: '__mcp_list__',
          label: 'MCP',
          icon: <Boxes className="h-3.5 w-3.5" />,
          items: mcpItems,
          emptyText: mcpsLoading ? '加载中…' : '暂无可用 MCP',
        },
      ],
      onSelect: () => {},
      format: (item) => `使用${item.name} `,
    },
  };
  return [
    ...(canUseSkills ? [skillCommand] : []),
    ...(canUseSkills ? [mcpCommand] : []),
    ...(canUseFiles ? [{
      id: '__file_entry__',
      name: 'file',
      description: '引用本会话已上传的文件',
      icon: <FileIcon className="h-3.5 w-3.5 text-muted-foreground" />,
      preventInsert: true,
      subConfig: {
        label: '文件',
        categories: [
          {
            key: '__session_file__',
            label: '文件',
            icon: <FileIcon className="h-3.5 w-3.5" />,
            items: fileItems,
            emptyText: filesLoading ? '加载中…' : '暂无可引用文件,请先上传',
          },
        ],
        onSelect: () => {},
        format: () => '',
      },
    } satisfies CommandItem] : []),
    {
      id: '__clear__',
      name: 'clear',
      description: '清空当前会话上下文',
      icon: <Eraser className="h-3.5 w-3.5 text-muted-foreground" />,
      preventInsert: true,
      onSelect: () => void onClear(),
    },
  ];
}
