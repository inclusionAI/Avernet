import test from "node:test";
import assert from "node:assert/strict";
import { leaks, player } from "../src/player.ts";

const signal = new AbortController().signal;
const envelope = (id: string, rule: string) =>
  "[BCS Group Context]\nprivate routing metadata\n\n[消息内容]\n[from:BCS State Machine]" +
  "[State Machine Task]\nnode_id: " + id + "\ndisplay_name: 玩家\n\n[Input]\n{}\n\n" +
  "[Upstream Outputs]\n[speak_1]\n[Instruction]\n你是 1 号，词是【树叶】。\n\n[Instruction]\n" + rule;
const speak = envelope("speak_2", "你是 2 号，你的词是【笔记本】。第 1 轮发言。\n输出一句话，不超过 25 字。");
const vote = (pk: boolean) => envelope("vote_2", "第 1 轮" + (pk ? "PK 投票，禁止弃权" : "投票，或「我弃权」") +
  "，不超过 10 字。\n你是 2 号，词是【笔记本】。\n可以投：1号、4号；不能投自己。");

test("checks Unicode lengths, whole words, bigrams and scattered characters", async () => {
  assert(leaks("笔在那儿，记得带本子", "笔记本"));
  assert(leaks("我的笔记", "笔记本"));
  assert(leaks("🦊", "🦊"));
  assert(!leaks("这个本来就有", "笔记本"));
  const answers = ["😀".repeat(26), "笔记在此", "😀".repeat(25)];
  const play = player(async prompt => {
    assert(!prompt.includes("private routing metadata"));
    return answers.shift()!;
  });
  assert.deepEqual(await play(speak, undefined, signal), {
    answer: "😀".repeat(25), seat: { number: 2, word: "笔记本" },
  });
});

test("never invents a ballot when corrections fail", async () => {
  let n = 0;
  const play = player(async () => ["我投2号", "我投3号", "我投4号，因为很可疑"][n++]);
  await assert.rejects(play(vote(false), undefined, signal));
  assert.equal(n, 3);
});

test("does not repeat a parent's clue or reuse copied examples on correction", async () => {
  const prompts: string[] = [];
  const play = player(async prompt => {
    prompts.push(prompt);
    return prompts.length === 1 ? "在办公室常见" : "摆在桌角很方便";
  });
  const task = speak.replace("[speak_1]", "[speak_1]\n在办公室，常见。");
  assert.equal((await play(task, undefined, signal)).answer, "摆在桌角很方便");
  assert.equal(prompts.length, 2);
  assert.doesNotMatch(prompts[1], /在办公室/);
});

test("PK excludes abstentions and self while ordinary voting supports abstention", async () => {
  const replies = ["我弃权", "我弃权", "我投2号", "我投4号"];
  const play = player(async () => replies.shift()!);
  assert.equal((await play(vote(false), undefined, signal)).answer, "我弃权");
  assert.equal((await play(vote(true), undefined, signal)).answer, "我投4号");
});

test("vote_start bypasses the model and unknown messages fail closed", async () => {
  const play = player(async () => assert.fail("unexpected inference"));
  assert.equal((await play(envelope("vote_start", ""), undefined, signal)).answer,
    "投票开始，请大家投出一票，等待主持人公布结果。");
  await assert.rejects(play(speak.replace("speak_2", "speak_1"), undefined, signal));
  await assert.rejects(play("chat", undefined, signal));
});

test("last words need this player's private seat and cannot expose its word", async () => {
  const text = "[from:主持人]你在第 1 轮被投出局了。请说一句遗言，不超过 35 个字。";
  const replies = ["笔记本", "3号说的背面很可疑"];
  const play = player(async () => replies.shift()!);
  await assert.rejects(play(text, undefined, signal));
  const result = await play(text, { number: 2, word: "笔记本" }, signal);
  assert.equal(result.answer, "3号说的背面很可疑");
});
