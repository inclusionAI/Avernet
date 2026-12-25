// Deterministic preview and component-test inputs. Production uses the host's BCS connection.
const actorIds = ['lin', 'chen', 'he', 'xu', 'lu', 'human'];
const names = ['小林', '阿陈', '小何', '阿许', '小陆', '你'];
const clues = ['总是放在门边。', '出门前会看天气。', '借出去容易忘了拿。', '收起来能放进包里。', '用完要晾一下。', '我习惯随身带着。'];
export const scenes = { speech: '发言', vote: '投票', pk: '平票加赛', 'pk-vote': '加赛投票', out: '出局', finished: '终局' };

export function notebookScenario(mode, attempt = 1) {
  if (!Object.hasOwn(scenes, mode)) throw new Error('Unknown notebook scene');
  const pk = mode.startsWith('pk');
  const voting = ['vote', 'pk-vote', 'finished'].includes(mode);
  const eliminated = mode === 'out';
  const finished = mode === 'finished';
  const submissions = [];
  const round = eliminated ? 3 : 2;
  const players = actorIds.map((actorId, i) => ({
    actorId, displayName: names[i], seatNumber: i + 1, isHuman: i === 5,
    alive: !eliminated || i !== 5,
  }));
  const history = {
    round: 1, stage: 'regular',
    speeches: players.map((p, i) => ({ ...p, text: clues[i] })),
  };
  const tie = [players[1], players[5]];
  const living = players.filter(p => p.alive);
  const turn = pk && !voting ? tie : living;
  const step = (p) => (voting ? 'vote_' : 'speak_') + p.seatNumber;
  const last = voting ? 'tally' : 'collect';
  const runId = 'notebook-preview-' + mode + (attempt > 1 ? '-' + attempt : '');
  const params = {
    runId, groupId: 'preview-group', sessionId: 'preview-chat', gameSessionId: 'notebook-preview',
    phase: pk ? (voting ? 'pk_voting' : 'pk_speaking') : (voting ? 'voting' : 'speaking'),
    round, attempt, currentViewerActorId: 'human',
    host: { actorId: 'host', displayName: '主持人' }, players, seatOrder: actorIds,
    turnOrder: turn.map(p => p.actorId), pkCandidates: pk ? tie.map(p => p.actorId) : [],
    nodeActorMap: Object.fromEntries([...turn.map(p => [step(p), p.actorId]), [last, 'host']]),
    publicHistory: [history], rules: { speechMaxChars: 25, forbidOwnWord: true },
    voteCandidates: (pk ? tie : living).filter(p => !p.isHuman).map(p => ({ ...p, eligible: true })),
    openingAnnouncement: voting ? '本轮收票中。' : undefined,
    autoRefresh: false, style: { height: '100%' },
  };
  const stepIds = turn.map(step);
  const nodes = [
    ...(voting ? [{ node_id: 'vote_start', status: 'completed' }] : []),
    ...turn.map((p,i) => ({
      node_id: step(p), attempt: 0,
      status: finished ? 'completed' : p.isHuman ? 'ready'
        : eliminated && i >= 2 ? (i === 2 ? 'running' : 'pending')
        : voting && i % 2 === 0 ? 'running' : 'completed',
    })),
    { node_id: last, status: finished ? 'completed' : 'pending' },
  ];
  const edges = voting ? stepIds.flatMap(id => [{ source: 'vote_start', target: id }, { source: id, target: last }])
    : stepIds.flatMap((id,i) => [...stepIds.slice(i+1),last].map(target => ({ source:id, target })));
  const json = (data) => Response.json({code:20000, data});
  async function fetch(url, init={}) {
    const pathname = new URL(String(url), 'http://preview.test').pathname;
    const tail = pathname.split('/').at(-1);
    if (init.method === 'POST' && tail === 'respond') {
      submissions.push(JSON.parse(init.body));
      const node = nodes.find(n => n.node_id === pathname.split('/').at(-2));
      if (node) node.status = 'completed';
      return json({accepted:true});
    }
    if (tail === 'graph') return json({run:{run_id:runId,status:finished?'completed':'running'}, nodes, edges});
    if (tail === 'pending-human-nodes') {
      if (submissions.length || eliminated || finished) return json([]);
      const ctx = voting ? {action:'vote', allowAbstain:!pk} : {action:'speech', word:'雨伞', maxChars:25, forbidOwnWord:true};
      return json([{node_id:step(players[5]),attempt:0,instruction:'[UNDERCOVER_UI_CONTEXT_V1]'+JSON.stringify({...ctx,round,seatNumber:6})+'[/UNDERCOVER_UI_CONTEXT_V1]'}]);
    }
    const node = nodes.find(n => n.node_id === tail);
    if (!node) throw new Error('Unexpected notebook preview route ' + pathname);
    let text;
    if (finished && tail === last) text = '终局揭晓\n平民胜利！主持人已公布本局结果。\n\n第 1 轮 · 常规投票\n全员弃权，无人出局。\n\n第 2 轮 · 常规投票\n2 号获得 4 票，4 号获得 2 票。\n2 号出局，最后一名卧底已被找出。';
    else if (stepIds.includes(tail)) text = voting ? '我投4号（未公开票面）' : ['下雨时才想起它。','我会记得把它带回来。','长短不一。','我在意它合起来有多长。','经常落在车上。','伸手就能拿到。'][Number(tail.split('_')[1])-1];
    return json({node:{...node,run_id:runId,artifact_text:text}});
  }
  return {params, fetch, submissions};
}
