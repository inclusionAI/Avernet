/**
 * 消息反馈快照序列化：把单条 assistant 消息的文本内容与 tool_execution blocks
 * 拼接为提交给 bot-message-feedback 的 message_content 快照，保证后端排查有完整
 * 上下文（工具执行也在被评价范围内）。
 *
 * 输出格式示例：
 *   原始文本回答
 *   ---
 *   Tool Calls:
 *   1. search_file (success)
 *      Input:
 *      {"query":"xxx"}
 *      Output:
 *      {"hits":[]}
 */
import type { Block, ToolExecutionBlock, ToolStep } from '@tc-chat/core';

function collectToolSteps(blocks?: Block[]): ToolStep[] {
  if (!blocks || blocks.length === 0) return [];

  const steps: ToolStep[] = [];
  for (const block of blocks) {
    if (block.type === 'tool_execution') {
      const toolBlock = block as ToolExecutionBlock;
      if (toolBlock.steps && toolBlock.steps.length > 0) {
        steps.push(...toolBlock.steps);
      }
    }
  }
  return steps;
}

/**
 * 序列化反馈内容：content + 可选的工具调用摘要段。
 * 无工具调用或无内容时退化为纯 content，不追加空段落。
 */
export function buildFeedbackMessageContent(
  content: string = '',
  blocks?: Block[],
): string {
  const toolSteps = collectToolSteps(blocks);
  if (!content.trim() && toolSteps.length === 0) {
    return content;
  }

  if (toolSteps.length === 0) {
    return content;
  }

  const toolCallsLines = toolSteps.map((step, index) => {
    const lines: string[] = [
      `${index + 1}. ${step.title}${step.status ? ` (${step.status})` : ''}`,
    ];
    if (step.input) {
      lines.push(
        '   Input:',
        ...step.input.split('\n').map((line) => `     ${line}`),
      );
    }
    if (step.output) {
      lines.push(
        '   Output:',
        ...step.output.split('\n').map((line) => `     ${line}`),
      );
    }
    return lines.join('\n');
  });

  const toolCallsSection = `---\nTool Calls:\n${toolCallsLines.join('\n\n')}`;

  if (!content.trim()) {
    return toolCallsSection;
  }

  return `${content}\n\n${toolCallsSection}`;
}

/**
 * 在给定消息列表中，找到 index 之前最近一条 role === 'user' 的消息索引。
 *
 * 用于 like/dislike 反馈时将 assistant 消息与发起本轮提问的 user 消息配对；
 * 找不到返回 -1（如 Bot 主动发起的开场消息）。
 */
export function getPrevUserMessageIndex(
  messages: { role: string }[],
  index: number,
): number {
  for (let i = index - 1; i >= 0; i--) {
    if (messages[i].role === 'user') {
      return i;
    }
  }
  return -1;
}
