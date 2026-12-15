import type { CommandItem } from '@tc-chat/ui/es/Sender';
import { Eraser, FileIcon, Plug, Terminal, Zap } from 'lucide-react';
import type { CommandKind, useBotCommandChips } from './useBotCommandChips';

const labels = { skill: '技能', mcp: 'MCP', cli: 'CLI' };
const icons = { skill: Zap, mcp: Plug, cli: Terminal };

interface Options {
  canUseFiles: boolean;
  canUseSkills: boolean;
  fileItems: CommandItem[];
  filesLoading: boolean;
  submenu?: { kind: CommandKind; items: CommandItem[]; loading: boolean; error?: string };
  skillsError?: string | null;
  onClear: () => void;
  select: ReturnType<typeof useBotCommandChips>['select'];
}

export function buildBotSessionCommandItems({
  canUseFiles, canUseSkills, fileItems, filesLoading, submenu, skillsError, onClear, select,
}: Options): CommandItem[] {
  function entry(kind: CommandKind): CommandItem {
    const label = labels[kind];
    const Icon = icons[kind];
    const current = submenu?.kind === kind ? submenu : undefined;
    const error = current?.error ?? (kind === 'skill' ? skillsError : undefined);
    return {
      id: `__${kind}_entry__`,
      name: kind,
      description: `调用${label}`,
      icon: <Icon className="h-3.5 w-3.5 text-muted-foreground" />,
      preventInsert: true,
      subConfig: {
        label,
        categories: [{
          key: `__${kind}_list__`,
          label,
          icon: <Icon className="h-3.5 w-3.5" />,
          items: current?.items ?? [],
          emptyText: current?.loading
            ? '加载中…'
            : error
              ? `${error}，请重新打开重试`
              : `暂无已激活的${kind === 'skill' ? '' : ' '}${label}`,
        }],
        onSelect: ({ id, name, disabled }) => {
          if (disabled) {
            console.debug('[bot-commands] Ignored disabled command', { kind });
            return;
          }
          select({ kind, id, name });
        },
        format: () => '',
      },
    };
  }
  return [
    ...(canUseSkills ? [entry('skill'), entry('mcp'), entry('cli')] : []),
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
