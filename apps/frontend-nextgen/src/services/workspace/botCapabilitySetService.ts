import { botEditorController } from '@/services/backendApi/bots/botEditorController';

export interface CommandResource {
  key: string;
  name: string;
  description?: string;
}

export async function listActiveFlatResources(botId: string, ownerId?: string) {
  const { data } = await botEditorController.listSkillSetResources(botId, ownerId);
  if (!Array.isArray(data)) throw new Error('能力资源列表响应不完整');
  const mcp = new Map<string, CommandResource>();
  const cli = new Map<string, CommandResource>();
  for (const set of data) {
    if (set.is_active !== true) continue;
    for (const server of set.mcps ?? []) {
      const key = server.server_code;
      if (key && !mcp.has(key)) mcp.set(key, { key, name: server.name || key, description: server.description });
    }
    for (const item of set.clis ?? []) {
      const key = item.cli_code || item.resource_code || item.code;
      if (key && !cli.has(key)) {
        cli.set(key, { key, name: item.name || item.cli_name || key, description: item.description || item.cli_desc });
      }
    }
  }
  return { mcp: [...mcp.values()], cli: [...cli.values()] };
}
