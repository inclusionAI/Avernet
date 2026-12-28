import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseTask, validAnswer } from '../src/tasks.js';

function node(nodeId: string, instruction: string, input: object = {}, upstream = '(none)') {
  return { content: `[State Machine Task]\nnode_id: ${nodeId}\n\n[Input]\n${JSON.stringify(input)}\n\n[Upstream Outputs]\n${upstream}\n\n[Instruction]\n${instruction}` };
}
test('speech uses instruction not quoted history and blocks private word', () => {
  const task = parseTask(node('speak_2', '你是2号，你的词是【雨伞】。不超过25字。', { history: '你是9号词是【秘密】' }));
  assert.equal(task.word, '雨伞');
  assert.equal(validAnswer('下雨时撑开伞', task), false);
  assert.equal(validAnswer('出门前看天气', task), true);
  assert.equal(validAnswer('好'.repeat(26), task), false);
});
test('PK candidates exclude self and eliminated seats', () => {
  const task = parseTask(node('vote_2', '禁止弃权。你是2号，词是【雨伞】。\n可以投：1号、2号、3号；不能投自己。', { alive: ['1号 玩家', '2号 玩家'] }));
  assert.deepEqual(task.allowed, [1]);
  assert.equal(validAnswer('我投1号', task), true);
  assert.equal(validAnswer('我投3号', task), false);
  assert.equal(validAnswer('我弃权', task), false);
});
test('ready and eulogy are distinct tasks', () => {
  assert.equal(parseTask(node('vote_start', '预备')).kind, 'ready');
  const task = parseTask({ content: '你在第2轮被投出局了。请说遗言，不超过60个字。' }, { seat: 2, word: '雨伞' });
  assert.equal(task.kind, 'eulogy');
  assert.equal(task.maxChars, 60);
  assert.throws(() => parseTask(node('tally', '主持人计票')));
});

test('speech and vote cannot use a previous private seat when current instruction omits it', () => {
  assert.throws(() => parseTask(node('speak_2', '请发言'), { seat: 2, word: '雨伞' }));
  assert.throws(() => parseTask(node('vote_2', '可以投：1号；'), { seat: 2, word: '雨伞' }));
});
