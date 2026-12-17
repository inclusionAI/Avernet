import type { ChatSendParams } from './types.js';

// Only delivery metadata and static reminders go in the prefix. Never quote a
// participant, a card or an upstream artifact. The manager still runs the commands.
export function undercoverManagerHint(params: ChatSendParams, id: string, bot: string | null, text: string) {
  const ctx = params.session_context;
  const session = params.bcs_session_id;
  if (ctx?.recipient_role !== 'manager' ||
      !bot || ctx.recipient !== bot || !session ||
      typeof ctx.message !== 'string' || !text.endsWith(ctx.message)) return;
  if (ctx.from_bot_id === 'bcs-system-message') {
    // V3 group deliveries carry the group ID in the nested context. The outer
    // session and key identify this game. State machine tasks below use the full ID.
    if (ctx.session_id !== params.bcs_group_id || params.session_key !== session) return;
    const opening = '<GroupContext>\n当前你在 bcn 群聊中，群聊相关信息如下\n\n## 群聊信息\n' +
      '* 群组ID: ' + params.bcs_group_id + '\n* 会话ID: ' + session + '\n* 群聊名称: 谁是卧底\n';
    if (!ctx.message.startsWith(opening) || !ctx.message.endsWith('</GroupContext>') ||
        ![ params.bcs_group_id, session, bot ].every(value => typeof value === 'string' && /^[\p{L}\p{N}_.:-]+$/u.test(value))) return;
    return 'GroupContext.session_id: ' + JSON.stringify(session) + '\nGroupContext.recipient: ' +
      JSON.stringify(bot) + '\n以上 recipient 是本次投递已核对的主持人 Bot ID。请按技能使用这个 ID，from 是发送方。';
  }
  if (ctx.from_bot_id !== 'bcs_state_machine' || ctx.session_id !== session) return;
  const node = /^smnode-sm-[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}-(collect|tally)-\d+$/.exec(id)?.[1];
  if (!node || !ctx.message.startsWith('[State Machine Task]\nnode_id: ' + node + '\n')) return;
  // Leave the following newline in place so adjacent duplicate headers are seen.
  const parts = ctx.message.split(/\n\[(Input|Upstream Outputs|Instruction)\](?=\n)/);
  if (parts.length !== 7 || parts[1] !== 'Input' || parts[3] !== 'Upstream Outputs' || parts[5] !== 'Instruction') return;
  if (![ parts[0], parts[2], parts[4] ].every(part => part.endsWith('\n'))) return;
  const instruction = parts[6].slice(1);
  try {
    if (JSON.parse(parts[2])?.game !== '谁是卧底') return;
  } catch {
    return;
  }
  if (node === 'collect' && instruction.startsWith('【裁判节点 · 本轮发言汇总】')) {
    return 'speeches-set --json 的键是座号字符串，值仅为对应 [speak_N] 下的原话字符串。不要复制 history 中的 player/text 对象。只播报裁判返回的遮蔽文本。';
  }
  if (node === 'tally' && instruction.startsWith('【裁判节点 · 计票】')) {
    return 'votes-set --json 逐席提交 [vote_N] 下的原文字符串，保留原标点和空格，不转成座号或身份 ID。结构化人类票也作为完整字符串。';
  }
}
