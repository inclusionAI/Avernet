/** botCapabilitySetService —— 对话命令面板的能力消费查询（Hook → Service → API Controller）。
 *
 * 2.0 重构后用户侧不再感知「能力集」概念：/skill、/mcp 快捷入口统一以
 * `/openapi/v1/bots/{bot_id}/skill-sets/resources` 为同源数据源，按 `is_active`
 * 过滤已激活能力集后展开为扁平清单（不透出能力集分组/命名）。
 *
 * 该投影只内嵌 `mcps` / `clis`，skills 需按集走 `skill-sets/{set_id}/skills` 逐集拉取；
 * 因此 skills 在本层扇出聚合，并按 `skill_id` 去重。单集失败只做降级计数，
 * 不阻塞其它已激活集的展示。
 */
import { botEditorController } from '@/services/backendApi/bots/botEditorController';

/** 扁平 Skill 消费视图（不含能力集归属，供 /skill 子面板直接渲染）。 */
export interface FlatSkillView {
  skillId: string;
  name: string;
  description?: string;
}

/** 扁平 MCP 消费视图（不含能力集归属，供 /mcp 子面板直接渲染）。 */
export interface FlatMcpView {
  serverCode: string;
  name: string;
  description?: string;
}

/** 扁平清单结果：`failedSetCount` 记录逐集降级数量，供调用方决定是否提示。 */
export interface FlatCapabilityResult<T> {
  items: T[];
  failedSetCount: number;
}

async function listActiveSkillSets(botId: string, ownerId?: string) {
  const res = await botEditorController.listSkillSetResources(botId, ownerId);
  return (res.data ?? []).filter((set) => set.is_active);
}

/** 全部已激活能力集内的 Skill 扁平淡化（按 skill_id 去重，保持首次出现顺序）。 */
export async function listFlatActiveSkills(
  botId: string,
  ownerId?: string,
): Promise<FlatCapabilityResult<FlatSkillView>> {
  const activeSets = await listActiveSkillSets(botId, ownerId);
  const settled = await Promise.allSettled(
    activeSets.map((set) => botEditorController.listSkillSetSkills(botId, set.id, ownerId)),
  );
  const seen = new Set<string>();
  const items: FlatSkillView[] = [];
  let failedSetCount = 0;
  settled.forEach((result) => {
    if (result.status === 'rejected') {
      failedSetCount += 1;
      return;
    }
    for (const skill of result.value.data ?? []) {
      const skillId = skill.skill_id;
      if (!skillId || seen.has(skillId)) continue;
      seen.add(skillId);
      items.push({
        skillId,
        name: skill.name || skillId,
        description: skill.description ?? undefined,
      });
    }
  });
  return { items, failedSetCount };
}

/** 全部已激活能力集内的 MCP 扁平淡化（按 server_code 去重，保持首次出现顺序）。 */
export async function listFlatActiveMcps(
  botId: string,
  ownerId?: string,
): Promise<FlatCapabilityResult<FlatMcpView>> {
  const activeSets = await listActiveSkillSets(botId, ownerId);
  const seen = new Set<string>();
  const items: FlatMcpView[] = [];
  for (const set of activeSets) {
    for (const mcp of set.mcps ?? []) {
      const serverCode = mcp.server_code;
      if (!serverCode || seen.has(serverCode)) continue;
      seen.add(serverCode);
      items.push({
        serverCode,
        name: mcp.name || serverCode,
        description: mcp.description ?? undefined,
      });
    }
  }
  return { items, failedSetCount: 0 };
}
