import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';

// Use the same UMD, mocked transport and privacy spies as the notebook suite.
export async function testReturnLine({ frame, act, scene, submitForm, assertPrivateSurfaces }) {
  const find = selector => frame.querySelector(selector);
  const line = () => find('[data-region="return-line"]');
  const flow = () => line().querySelector('.workflow');
  const feed = () => line().querySelector('[aria-label="对局时间线"]').textContent;
  const click = async name => {
    const button = [...frame.querySelectorAll('button')].find(b => b.textContent === name);
    assert.ok(button && !button.disabled, name);
    await act(async () => button.click());
  };
  const check = selector => act(async () => find(selector).click());
  const refresh = () => check('[aria-label="刷新游戏状态"]');
  const edit = update => async (url, response) => {
    const payload = await response.json();
    update(String(url).split('/').pop(), payload.data);
    return Response.json(payload);
  };

  let retry = false;
  await scene('speech', edit((route, data) => {
    if (retry && route === 'graph') data.nodes.find(n => n.node_id === 'speak_1').attempt = 1;
  }));
  await click('回到现场');
  assert.equal(flow().querySelectorAll('.step').length, 7);
  assert.doesNotMatch(flow().textContent, /重试/);
  assert.match(feed(), /下雨时才想起/);
  retry = true;
  await refresh();
  assert.match(flow().textContent, /重试 1/);
  assert.doesNotMatch(feed(), /下雨时才想起|重新发言|平票加赛/);
  await click('显示');
  assert.match(find('form').textContent, /雨伞/);
  assert.doesNotMatch(line().innerHTML, /雨伞/);
  await click('标记离席');
  assert.equal(Boolean(find('form')), false);
  assert.doesNotMatch(frame.innerHTML, /雨伞/);
  assert.match(feed(), /新增 0 项/);
  await refresh();
  assert.match(feed(), /新增 0 项/);
  await click('看全部');
  assert.match(feed(), /第 1 轮/);
  await click('只看新增');
  const vote = await scene('vote', undefined, p => {
    p.publicHistory.push({round:2, speeches:[
      {...p.players[1], text:'离席前已经看过'},
      {...p.players[5], text:'新公开的线索'},
    ]});
    p.voteHistory = [{round:2, stage:'regular', votes:[{seatNumber:1, displayName:'小林', text:'不可显示的票向'}],
      counts:[{seatNumber:2, votes:99}]}];
  });
  assert.match(feed(), /新公开的线索/);
  assert.doesNotMatch(feed(), /离席前已经看过|第 1 轮/);
  assert.doesNotMatch(frame.innerHTML, /雨伞|未公开票面|我会记得把它带回来|不可显示的票向|99票/);
  assert.equal(flow().querySelectorAll('.step').length, 3);
  assert.equal(flow().querySelectorAll('.step:nth-child(2) .node').length, 6);
  await click('回到当前');
  await check('input[value="__abstain__"]');
  assert.equal(find('[type=submit]').disabled, true);
  await submitForm();
  assert.equal(vote.submissions.length, 0);
  // Recheck new clues without folding the form or persisting a ballot.
  await check('[type=checkbox]');
  await click('回看新增');
  assert.match(feed(), /新公开的线索/);
  assert.doesNotMatch(feed(), /离席前已经看过|不可显示的票向/);
  assert.equal(find('input[value="__abstain__"]').checked, true);
  assert.equal(find('[type=checkbox]').checked, true);
  assert.equal(vote.submissions.length, 0);
  await click('看全部');
  assert.match(feed(), /离席前已经看过/);
  await check('[type=checkbox]');
  await check('[type=checkbox]');
  await check('input[value="lin"]');
  assert.equal(find('[type=checkbox]').checked, false);
  await check('[type=checkbox]');
  await click('标记离席');
  const revote = await scene('vote', undefined, undefined, 2);
  assert.doesNotMatch(feed(), /回看新增/);
  assert.match(line().textContent, /重新投票，旧票作废/);
  assert.doesNotMatch(flow().textContent, /重试/);
  await click('回到当前');
  assert.equal(find('input:checked'), null);
  await check('input[value="__abstain__"]');
  await check('[type=checkbox]');
  await submitForm();
  assert.deepEqual(JSON.parse(revote.submissions[0].content), {kind:'vote',abstain:true});

  await scene('pk');
  assert.match(line().textContent, /平票加赛/);
  assert.equal(flow().querySelectorAll('.node').length, 3);
  assert.doesNotMatch(flow().textContent, /并行/);
  await scene('pk-vote');
  assert.equal(flow().querySelectorAll('.step:nth-child(2) .node').length, 6);
  assert.equal(find('[type=radio]').value, 'chen');
  assert.equal(frame.querySelectorAll('[type=radio]').length, 1);
  assert.doesNotMatch(line().innerHTML, /未公开票面|我在意它合起来有多长/);
  assert.match(feed(), /暂无公开发言记录/);
  await scene('out');
  assert.match(line().textContent, /你已出局/);
  assert.equal(Boolean(find('form')), false);

  await scene('speech', edit((route, data) => {
    if (route === 'pending-human-nodes') data[0].timeout_deadline_ms = Date.now() - 10;
  }));
  await act(() => new Promise(resolve => setTimeout(resolve, 10)));
  assert.equal(Boolean(find('form')), false);
  assert.match(line().querySelector('.signal').textContent, /操作已过期/);
  assert.doesNotMatch(line().textContent, /6号 发言中|你发言中/);
  await scene('vote', edit((route, data) => {
    if (route === 'pending-human-nodes') data[0].attempt = 3;
  }));
  assert.equal(Boolean(find('form')), false);
  await scene('speech', edit((route, data) => {
    if (route === 'pending-human-nodes') data[0].instruction = data[0].instruction.replace('"seatNumber":6','"seatNumber":2');
  }));
  assert.equal(Boolean(find('form')), false);
  let attempt = 0;
  await scene('vote', edit((route, data) => {
    if (route === 'graph') data.nodes.find(n => n.node_id === 'vote_6').attempt = attempt;
    if (route === 'pending-human-nodes') data[0].attempt = attempt;
  }));
  await check('input[value=lin]');
  await check('[type=checkbox]');
  attempt++;
  await refresh();
  assert.equal(find('input:checked'), null, 'retry starts with an empty choice');
  assert.doesNotMatch(line().textContent, /重新投票|平票加赛/);
  const working = globalThis.fetch;
  globalThis.fetch = async () => Response.json({message:'雨伞'}, {status:503});
  await refresh();
  assert.equal(Boolean(find('form')), false);
  assert.doesNotMatch(frame.innerHTML, /雨伞/);
  assert.match(line().textContent, /同步中断/);
  // A transport can echo private context in its error body. Changing
  // themes after the failure must not reveal that text.
  for (const name of ['夹页手记', '夹页手记', '回到现场']) {
    await click(name);
    assert.equal(frame.textContent.includes('雨伞'), false, 'raw transport error after switching themes');
    assert.match(frame.textContent, /刷新失败/);
    assert.equal(Boolean(find('form')), false);
  }
  globalThis.fetch = working;
  await refresh();
  await check('input[value=lin]');
  await check('[type=checkbox]');
  const good = globalThis.fetch;
  globalThis.fetch = (url, init) => init.method === 'POST'
    ? Response.json({message:'private conflict'}, {status:409}) : good(url, init);
  await submitForm();
  await refresh();
  assert.equal(Boolean(find('form')), false, 'a stale pending list must not reactivate a rejected input');

  // The pending list and graph come from separate reads. Losing a pending item
  // for a poll is not evidence of a new action.
  globalThis.fetch = (url, init) => url.endsWith('/pending-human-nodes')
    ? Response.json({ code: 20000, data: [] }) : good(url, init);
  await refresh();
  globalThis.fetch = good;
  await refresh();
  assert.equal(Boolean(find('form')), false, 'the same rejected input returned after an empty list');
  attempt++;
  await refresh();
  assert.ok(find('form'), 'a new graph attempt must be actionable');
  assert.equal(find('input:checked'), null);
  // A late conflict may arrive while the list is empty.
  const late = Promise.withResolvers();
  let empty = false;
  globalThis.fetch = (url, init) => init.method === 'POST' ? late.promise
    : empty && url.endsWith('/pending-human-nodes') ? Response.json({ code: 20000, data: [] }) : good(url, init);
  await check('input[value=lin]');
  await check('[type=checkbox]');
  await submitForm();
  empty = true;
  await refresh();
  await act(async () => late.resolve(Response.json({}, { status: 409 })));
  empty = false;
  await refresh();
  assert.equal(Boolean(find('form')), false, 'lost a delayed rejection');
  attempt--;
  await refresh();
  assert.equal(Boolean(find('form')), false, 'a previously rejected attempt cannot reappear');

  // Completion can precede a readable clue. A placeholder isn't a read receipt.
  for (const lag of ['attempt', 'body', 'status']) {
    let delivered = false;
    await scene('speech', edit((route, data) => {
      if (lag === 'attempt' && route === 'graph') data.nodes.find(n => n.node_id === 'speak_2').attempt = 1;
      if (route !== 'speak_2') return;
      if (delivered) {
        if (lag === 'attempt') data.node.attempt = 1;
        data.node.artifact_text = '补到的公开线索';
      } else if (lag === 'body') delete data.node.artifact_text;
      else if (lag === 'status') data.node.status = 'running';
    }));
    assert.match(feed(), /2号 已发言/);
    assert.doesNotMatch(feed(), /我会记得把它带回来/);
    await click('标记离席');
    await refresh();
    assert.match(feed(), /新增 0 项/);
    delivered = true;
    await refresh();
    assert.match(feed(), /新增 1 项.*2号 补到的公开线索/);
    await click('回到当前');
    await click('标记离席');
    await refresh();
    assert.match(feed(), /新增 0 项/);
    await scene('vote', undefined, p => {
      p.publicHistory.push({round:2, speeches:[{...p.players[1], text:'补到的公开线索'}]});
    });
    assert.doesNotMatch(feed(), /补到的公开线索/, 'a re-marked clue must fold into history');
    await click('回到当前');
  }

  // A single retried node invalidates only its own alias, even when the
  // final published speech has identical text to the replacement node.
  let retried = false;
  await scene('speech', edit((route, data) => {
    if (!retried) return;
    if (route === 'graph') data.nodes.find(n => n.node_id === 'speak_2').attempt = 1;
    if (route === 'speak_2') Object.assign(data.node, { attempt: 1, artifact_text: '第二席新线索' });
  }));
  await click('标记离席');
  retried = true;
  await refresh();
  assert.match(feed(), /第二席新线索/);
  await scene('vote', undefined, p => {
    p.publicHistory.push({round:2, speeches:p.players.map(s =>
      ({...s, text:s.seatNumber === 2 ? '第二席新线索' : '已读线索' + s.seatNumber}))});
  });
  assert.match(feed(), /第二席新线索/);
  assert.doesNotMatch(feed(), /已读线索[1345]/);
  await click('回到当前');

  // A replacement speech run reuses the seats, but their clues can change.
  await scene('speech');
  await click('标记离席');
  await scene('speech', edit((route, data) => {
    if (route.startsWith('speak_')) data.node.artifact_text = '替换线索' + route.slice(-1);
  }), undefined, 2);
  assert.match(feed(), /重新发言.*替换线索5/);
  await scene('vote', undefined, p => {
    p.publicHistory.push({round:2, speeches:p.players.map(s => ({...s, text:'替换线索' + s.seatNumber}))});
  });
  assert.equal(feed().match(/替换线索/g)?.length, 6, 'missing revised clues after a reopened speech run');
  assert.doesNotMatch(feed(), /我会记得把它带回来|第 1 轮|未公开票面/);
  await click('回到当前');

  await scene('finished');
  assert.ok(find('[role=dialog]'));
  await click('回到时间线');
  assert.doesNotMatch(line().textContent, /并行收票|收票中|轮到你/);
  globalThis.fetch = async () => Response.json({message:'private transport detail'}, {status:503});
  await refresh();
  assert.match(frame.textContent, /刷新失败/);
  assert.equal(find('[role=dialog]'), null);
  assert.doesNotMatch(frame.innerHTML, /private transport detail/);
  await click('查看终局');
  assert.ok(find('[role=dialog]'));
  await click('回到时间线');
  await scene('speech');
  await click('标记离席');
  await scene('speech', undefined, p => { p.gameSessionId = 'other-game'; });
  assert.equal(line(), null);
  await click('回到现场');
  assert.doesNotMatch(feed(), /离席标记/);
  // At 487 px the narrow and medium padding put the content on opposite
  // sides of the breakpoint. Only the fixed border box should decide.
  const previousObserver = globalThis.ResizeObserver;
  let measure;
  globalThis.ResizeObserver = class {
    constructor(callback) { measure = callback; }
    observe() {}
    disconnect() {}
  };
  try {
    await scene('vote', undefined, p => { p.groupId = 'resize'; });
    await click('回到现场');
    const panel = find('[data-panel-viewport]');
    for (const width of [455, 463, 455]) {
      await act(async () => measure([{ borderBoxSize: [{ inlineSize: 487 }], contentRect: { width } }]));
      assert.equal(panel.dataset.layout, 'medium');
    }
  } finally {
    globalThis.ResizeObserver = previousObserver;
  }

  // All themes can show a receipt from the public graph. Opening a
  // seat or returning to an interrupted vote must not read a ballot payload.
  for (const mode of ['vote', 'pk-vote']) {
    const ballots = [];
    await scene(mode, edit(route => {
      if (/^vote_[1-6]$/.test(route)) ballots.push(route);
    }), p => { p.groupId = 'ballots-' + mode; });
    await check('button[aria-label^="打开 2号"]');
    assert.match(find('[role=dialog]').textContent, /已投票/);
    await click('关闭');
    await click('夹页手记');
    await refresh();
    await click('裁决台账');
    await refresh();
    await click('回到现场');
    await refresh();
    assert.match(feed(), /2号 已投票/);
    assert.deepEqual(ballots, [], 'ballot details must stay at BCS');
  }

  // Drive the scheduler deterministically. Short checks must not refetch
  // inputs on a stable graph, or override an explicit host cadence.
  const timer = window.setTimeout;
  const clock = Date.now;
  let next, now = clock(), reads = 0, graphs = 0, moved = false;
  try {
    Date.now = () => now;
    Object.defineProperty(document, 'hidden', { value: false, configurable: true, writable: true });
    window.setTimeout = (fn, ms, ...args) => {
      if (![500, 1000, 3000, 5100].includes(ms)) return timer(fn, ms, ...args);
      next = { fn, ms };
      return -1;
    };
    const advance = async ms => {
      assert.equal(next?.ms, ms);
      now += ms;
      const { fn } = next;
      next = undefined;
      await act(async () => fn());
    };
    const update = edit((route, data) => {
      if (route === 'graph') {
        graphs++;
        if (moved) data.nodes.find(n => n.node_id === 'vote_3').status = 'completed';
      }
      if (route === 'pending-human-nodes') reads++;
    });
    await scene('vote', update, p => { p.groupId = 'poll'; p.autoRefresh = true; });
    await advance(3000);
    await click('回到现场');
    await advance(3000);
    await advance(1000);
    assert.equal(graphs, 4);
    assert.equal(reads, 3);
    moved = true;
    await advance(1000);
    assert.equal(reads, 4);
    assert.match(feed(), /3号 已投票/);
    // Only a new high-water mark earns a midpoint graph check. An idle
    // ballot returns to one second and keeps the full read at three.
    await advance(500);
    assert.equal(reads, 4);
    await advance(500);
    assert.equal(reads, 4);
    await advance(1000);
    await advance(1000);
    assert.equal(reads, 5, 'a stable graph must still refresh pending inputs');
    assert.equal(graphs, 9, 'only one extra graph probe for a new receipt');
    document.hidden = true;
    await advance(1000);
    await advance(3000);
    document.hidden = false;
    // A queued midpoint must back off when the page is hidden. No
    // background full read is allowed to replace that half-second probe.
    moved = false;
    await scene('pk-vote', update, p => { p.groupId = 'hidden'; p.autoRefresh = true; });
    await click('回到现场');
    moved = true;
    await advance(3000);
    const visibleGraphs = graphs;
    document.hidden = true;
    await advance(500);
    assert.equal(graphs, visibleGraphs);
    assert.equal(next?.ms, 3000);
    document.hidden = false;
    await scene('vote', update, p => { p.groupId = 'explicit'; p.autoRefresh = true; p.pollingInterval = 5100; });
    await click('回到现场');
    await advance(5100);
    assert.equal(next?.ms, 5100);
    // A failed return must not consume the only read position. Simulate
    // two observations in the same stage, without inventing any new clue.
    await check('input[value="chen"]');
    await check('[type=checkbox]');
    await click('标记离席');
    const normalFetch = globalThis.fetch;
    globalThis.fetch = async () => { throw new Error('private transport detail'); };
    await click('回到当前');
    assert.ok(line().querySelector('.signal').textContent.includes('同步中断'));
    assert.match(feed(), /离席标记/, 'a failed check must preserve the return point');
    assert.equal(find('form'), null);
    assert.doesNotMatch(frame.innerHTML, /private transport detail/);
    globalThis.fetch = normalFetch;
    await click('回到当前');
    assert.ok(find('form'));
    assert.doesNotMatch(feed(), /离席标记/);

    // Recovery on the same input should resume at the selected seat.
    assert.ok(find('input[value="chen"]').checked && find('[type=checkbox]').checked);
    assert.equal(document.activeElement?.getAttribute('value'), 'chen', 'resume the selected vote');
    await check('input[value="__abstain__"]');
    await click('标记离席');
    await click('回到当前');
    assert.equal(document.activeElement?.getAttribute('value'), '__abstain__');
    assert.equal(find('[type=checkbox]').checked, false);

    // The fresh pending read on return takes priority over an older local vote.
    await click('标记离席');
    const pending = Promise.withResolvers();
    const healthy = globalThis.fetch;
    globalThis.fetch = (url, init) => url.endsWith('/pending-human-nodes') ? pending.promise : healthy(url, init);
    await click('回到当前');
    assert.equal(Boolean(find('form')), false);
    await act(async () => pending.resolve(Response.json({ code: 20000, data: [] })));
    assert.equal(Boolean(find('form')), false);
    globalThis.fetch = healthy;
  } finally {
    window.setTimeout = timer;
    Date.now = clock;
    delete document.hidden;
  }

  // Leaving the recap through a theme button must also check the pending
  // node. A completed ballot may still be present in the last local view.
  for (const [label, theme] of [['夹页手记', 'notebook'], ['裁决台账', 'ledger']]) {
    const game = await scene('vote', undefined, p => {
      p.groupId = 'switch-away-' + theme; p.autoRefresh = true;
    });
    await click('回到现场');
    await check('input[value="chen"]');
    await check('[type=checkbox]');
    await click('标记离席');
    const healthy = globalThis.fetch;
    const pending = Promise.withResolvers();
    let reads = 0;
    globalThis.fetch = (url, init) => {
      if (!url.endsWith('/pending-human-nodes')) return healthy(url, init);
      reads++;
      return pending.promise;
    };
    await click(label);
    assert.equal(Boolean(find('form')), false, 'switch restored a previously confirmed vote before validation');
    assert.equal(find('.signal button').getAttribute('aria-disabled'), 'true');
    // The controls stay focusable while busy. Repeated activation cannot
    // supersede the check or redirect it to another theme.
    await click('回到当前');
    await click('返回圆桌');
    assert.equal(reads, 1);
    await act(async () => pending.resolve(Response.json({ code: 20000, data: [] })));
    assert.ok(find('[data-panel-theme=' + theme + ']'));
    assert.equal(Boolean(find('form')), false);
    assert.equal(game.submissions.length, 0);
    globalThis.fetch = healthy;
  }

  // Manual polling still permits an explicit return. Do not silently
  // reopen a confirmed ballot when the referee has already withdrawn it.
  {
    let closed = false;
    const game = await scene('vote', edit((route, data) => {
      if (closed && route === 'pending-human-nodes') data.length = 0;
    }), p => { p.groupId = 'manual-away'; p.autoRefresh = false; });
    await click('回到现场');
    await check('input[value="__abstain__"]');
    await check('[type=checkbox]');
    await click('标记离席');
    closed = true;
    await click('回到当前');
    assert.equal(Boolean(find('form')), false, 'manual return revived a withdrawn input');
    assert.equal(game.submissions.length, 0);
  }

  // A successful HTTP request for a different run cannot verify this
  // checkpoint. Keep both the recap and the unsubmitted draft until retry.
  {
    let other = false;
    const game = await scene('vote', edit((route, data) => {
      if (other && route === 'graph') data.run.run_id = 'unrelated-run';
    }), p => { p.groupId = 'wrong-graph'; });
    await click('回到现场');
    await check('input[value="lin"]');
    await check('[type=checkbox]');
    await click('标记离席');
    other = true;
    await click('返回圆桌');
    assert.ok(line(), 'an unrelated graph consumed the checkpoint');
    assert.match(feed(), /离席标记/);
    assert.equal(Boolean(find('form')), false);
    other = false;
    await click('返回圆桌');
    assert.ok(find('[data-panel-theme=room]'));
    assert.ok(find('input[value="lin"]').checked && find('[type=checkbox]').checked);
    assert.equal(document.activeElement?.getAttribute('value'), 'lin');
    assert.equal(game.submissions.length, 0);
    const normal = globalThis.fetch;
    globalThis.fetch = (url, init) => init.method === 'POST'
      ? Response.json({message:'未公开票面'}, {status:503}) : normal(url, init);
    await submitForm();
    assert.match(frame.textContent, /提交失败/);
    await click('回到现场');
    assert.equal(frame.textContent.includes('未公开票面'), false, 'raw submit error persisted across themes');
    globalThis.fetch = normal;
  }

  // A vote can stop before any additional ballot arrives. The transition
  // itself is a public change, even with the same round, attempt and seats.
  let failStage = false;
  await scene('vote', edit((route, data) => {
    if (route === 'graph' && failStage) data.run.status = 'failed';
  }), p => { p.groupId = 'public-transition'; });
  await click('回到现场');
  await click('标记离席');
  assert.match(feed(), /新增 0 项/);
  failStage = true;
  await refresh();
  assert.match(feed(), /新增 1 项.*本阶段中断/);
  await refresh();
  assert.match(feed(), /新增 1 项/);
  assert.ok(!find('form'));

  // Removing a node while its pending record lingers must close the same
  // action in every theme. A theme change cannot validate a stale input.
  await scene('vote', edit((route, data) => {
    if (route === 'graph') data.nodes = data.nodes.filter(n => n.node_id !== 'vote_6');
  }), p => { p.groupId = 'missing-node'; });
  for (const name of ['回到现场', '夹页手记', '夹页手记']) {
    await click(name);
    assert.equal(find('form'), null, 'stale action after switching with ' + name);
  }

  // During a real failed vote, BCS still reported an open sibling as running.
  const stopped = p => { p.groupId = 'halt-regression'; };
  await scene('vote', undefined, stopped);
  assert.doesNotMatch(find('[data-room-composition]').textContent, /发言中/);
  await scene('vote', edit((route, data) => {
    if (route !== 'graph') return;
    data.run.status = 'failed';
    data.nodes.find(n => n.node_id === 'vote_3').status = 'failed';
    data.nodes.find(n => n.node_id === 'vote_6').status = 'running';
  }), stopped, 2);
  assert.doesNotMatch(find('[data-room-composition]').textContent, /发言中|需要你操作|等待投票/);
  await click('回到现场');
  assert.equal(find('form'), null);
  assert.match(line().querySelector('.signal').textContent, /本阶段中断/);
  assert.doesNotMatch(line().querySelector('.stops').textContent, /待投|发言中/);
  assert.match(flow().textContent, /中断时/);
  assert.equal(find('[data-node-id=vote_6]').dataset.nodeStatus, 'running');
  await click('返回圆桌');
  assert.doesNotMatch(find('[data-room-composition]').textContent, /需要你操作|发言中|等待投票/);

  // A valid reply to a single node need not result in a completed vote.
  let failAfterVote = false;
  await scene('vote', edit((route, data) => {
    if (route === 'graph' && failAfterVote) data.run.status = 'failed';
  }), stopped, 3);
  await check('input[value="lin"]');
  await check('[type=checkbox]');
  await submitForm();
  const dock = () => find('[data-region=action-dock]').textContent;
  assert.match(dock(), /已提交/);
  failAfterVote = true;
  await refresh();
  assert.doesNotMatch(dock(), /提交成功|已提交|等待其他玩家/);
  assert.match(dock(), /本阶段未正常完成/);

  // Replacing a UMD payload remounts the panel in singlebox. Use the browser
  // Storage object with a deterministic Web Crypto stand-in in JSDOM.
  Object.defineProperty(window.crypto, 'subtle', { value: {
    async digest(_, data) { return createHash('sha256').update(data).digest(); },
  } });
  const scope = p => { p.groupId = 'return-line-test'; };
  await scene('speech', undefined, scope);
  await click('回到现场');
  await click('显示');
  await click('夹页手记');
  assert.doesNotMatch(find('form').textContent, /雨伞/, 'switching views conceals a revealed card');
  await click('回到现场');
  await click('显示');
  await click('标记离席');
  const tab = window.sessionStorage;
  assert.equal(tab.length, 1);
  const key = tab.key(0);
  assert.match(key, /^avernet\.line\.1\.[a-zA-Z0-9+/]{43}=$/);
  const mark = JSON.parse(tab.getItem(key));
  assert.deepEqual(Object.keys(mark).sort(), ['attempt', 'keys', 'step']);
  assert.ok(mark.keys.every(k => /^[0-9./]+$/.test(k)));
  await scene('vote', undefined, p => { scope(p); p.currentViewerActorId = 'chen'; });
  assert.equal(line(), null, 'the marker belongs to a different seat');
  await scene('vote', undefined, scope);
  assert.match(feed(), /离席标记/);
  assert.equal(Boolean(find('form')), false);
  await click('回到当前');
  await check('input[value="lin"]');
  assert.equal(tab.getItem(key), 'null', 'a ballot cannot enter the checkpoint');
  await check('[type=checkbox]');
  const success = globalThis.fetch;
  globalThis.fetch = (url, init) => init.method === 'POST'
    ? Response.json({message:'private conflict'}, {status:409}) : success(url, init);
  await submitForm();
  await scene('vote');
  await scene('vote', undefined, scope);
  assert.equal(Boolean(find('form')), false, 'remount must not resurrect a rejected vote');
  await click('返回圆桌');
  assert.equal(Boolean(find('form')), false, 'changing theme must not unlock a rejected input');
  await scene('vote');
  await scene('vote', undefined, scope);
  assert.equal(line(), null);
  assert.equal(Boolean(find('form')), false, 'a room remount must honor a previous rejection');
  await click('夹页手记');
  assert.equal(Boolean(find('form')), false, 'the same input in the notebook is also stale');
  await click('回到现场');
  assert.doesNotMatch(JSON.stringify(tab), /雨伞|lin"|private conflict|vote_6|notebook-preview/);
  await scene('vote', undefined, scope, 2);
  assert.ok(find('form'));
  assert.equal(find('input:checked'), null);
  await click('返回圆桌');
  assert.equal(tab.getItem(key), null);
  // Singlebox unmounts the UMD host between runs. A different viewer still
  // starts in the room. Only a theme name may survive outside Return Line.
  await click('夹页手记');
  await check('input[value="lin"]');
  await check('[type=checkbox]');
  assert.equal(tab.getItem(key), JSON.stringify('notebook'));
  await scene('speech', undefined, p => { p.groupId = 'other'; });
  assert.ok(find('[data-panel-theme=room]'));
  await scene('vote', undefined, scope, 3);
  assert.ok(find('[data-panel-theme=notebook]'), 'same viewer keeps the active theme');
  assert.equal(find('input:checked'), null, 'never restore a ballot with the theme');
  await click('夹页手记');
  assert.equal(tab.getItem(key), null);
  await click('裁决台账');
  assert.equal(tab.getItem(key), JSON.stringify('ledger'));
  await scene('speech', undefined, p => { p.groupId = 'other'; });
  assert.ok(find('[data-panel-theme=room]'));
  await scene('vote', undefined, scope, 3);
  assert.ok(find('[data-panel-theme=ledger]'));
  assert.equal(find('input:checked'), null);
  await click('裁决台账');
  assert.equal(tab.getItem(key), null);
  tab.setItem(key, '{broken');
  await scene('speech');
  await scene('speech', undefined, scope);
  assert.equal(line(), null);
  tab.clear();
  const storage = Object.getOwnPropertyDescriptor(window, 'sessionStorage');
  try {
    Object.defineProperty(window, 'sessionStorage', { get() { throw new Error('blocked'); } });
    await scene('speech');
    await click('回到现场');
    await click('标记离席');
    await scene('vote');
    assert.match(feed(), /离席标记/);
  } finally {
    Object.defineProperty(window, 'sessionStorage', storage);
  }
  assertPrivateSurfaces();
  console.log('Return Line passed: public deltas, privacy, PK, retry, revote, stale input and refresh failure.');
}