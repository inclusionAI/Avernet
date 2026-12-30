import { serviceBotStageLabel } from '@/domain/botWorkshop';
import type { BotDomain } from '@/services/botWorkshop';
import { FolderOpen, LogOut, Power, RefreshCw, Server, Trash2 } from 'lucide-react';
import type { ReactNode } from 'react';

export type BotCardManagementAction =
  | 'activate'
  | 'open_folder'
  | 'delete'
  | 'restart'
  | 'engine_restart'
  | 'upgrade'
  | 'leave_collaboration';

export const lifecycleLabel: Record<BotDomain['lifecycle'], string> = {
  draft: '草稿',
  deploying: '部署中',
  prestable: '预发',
  running: serviceBotStageLabel.online,
  offline: '已下线',
  failed: '创建失败',
  unknown: '状态未知',
};

export function botLifecycleLabel(bot: BotDomain): string {
  if (bot.serviceMode === 'service' && bot.lifecycle === 'prestable') {
    return serviceBotStageLabel.verify;
  }
  return lifecycleLabel[bot.lifecycle];
}

export const actionLabel: Record<BotCardManagementAction, string> = {
  activate: '激活 Bot',
  open_folder: '打开本地目录',
  delete: '删除',
  restart: '重启 Bot',
  engine_restart: '重启引擎',
  upgrade: '开启服务化',
  leave_collaboration: '退出协作',
};

export const actionIcon: Record<BotCardManagementAction, ReactNode> = {
  activate: <Power className="size-4" />,
  open_folder: <FolderOpen className="size-4" />,
  delete: <Trash2 className="size-4" />,
  restart: <RefreshCw className="size-4" />,
  engine_restart: <Power className="size-4" />,
  upgrade: <Server className="size-4" />,
  leave_collaboration: <LogOut className="size-4" />,
};
