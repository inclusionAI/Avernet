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
    await act(() => button.click());
  };
  const check = selector => act(() => find(selector).click());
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
  assert.equal(find('form'), null);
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
  await check('[type=checkbox]');
  await check('input[value="lin"]');
  assert.equal(find('[type=checkbox]').checked, false);
  await check('[type=checkbox]');
  await click('标记离席');
  const revote = await scene('vote', undefined, undefined, 2);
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
  assert.equal(find('form'), null);

  await scene('speech', edit((route, data) => {
    if (route === 'pending-human-nodes') data[0].timeout_deadline_ms = Date.now() - 10;
  }));
  await act(() => new Promise(resolve => setTimeout(resolve, 10)));
  assert.equal(find('form'), null);
  await scene('vote', edit((route, data) => {
    if (route === 'pending-human-nodes') data[0].attempt = 3;
  }));
  assert.equal(find('form'), null);
  await scene('speech', edit((route, data) => {
    if (route === 'pending-human-nodes') data[0].instruction = data[0].instruction.replace('"seatNumber":6','"seatNumber":2');
  }));
  assert.equal(find('form'), null);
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
  assert.equal(find('form'), null);
  assert.doesNotMatch(frame.innerHTML, /雨伞/);
  assert.match(line().textContent, /同步中断/);
  globalThis.fetch = working;
  await refresh();
  await check('input[value=lin]');
  await check('[type=checkbox]');
  const good = globalThis.fetch;
  globalThis.fetch = (url, init) => init.method === 'POST'
    ? Response.json({message:'private conflict'}, {status:409}) : good(url, init);
  await submitForm();
  await refresh();
  assert.equal(find('form'), null, 'a stale pending list must not reactivate a rejected input');

  await scene('finished');
  assert.ok(find('[role=dialog]'));
  await click('回到时间线');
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
  assertPrivateSurfaces();
  console.log('Return Line passed: public deltas, privacy, PK, retry, revote, stale input and refresh failure.');
}