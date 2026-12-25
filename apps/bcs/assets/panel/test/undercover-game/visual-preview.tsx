import React from 'react';import{createRoot}from'react-dom/client';import UndercoverGamePanel from '../../src/undercover-game/UndercoverGamePanel';
const query=new URLSearchParams(location.search);const mode=query.get('mode')??'observe';const width=Math.max(280,Math.min(1000,Number(query.get('width'))||320));const height=Math.max(280,Math.min(1000,Number(query.get('height'))||600));const bubbleSeat=Number(query.get('bubbleSeat'))||5;let submitted=false;
const pk=mode.startsWith('pk-');const voting=mode==='vote'||mode==='pk-vote';
const players=[{actorId:'a',displayName:'话痨小满',seatNumber:1},{actorId:'human',displayName:'你',seatNumber:2,isHuman:true},{actorId:'c',displayName:'稳健老陈',seatNumber:3},{actorId:'d',displayName:'戏精阿浪',seatNumber:4},{actorId:'e',displayName:'和事佬阿和',seatNumber:5},{actorId:'f',displayName:'逻辑控林工',seatNumber:6}];
const params={runId:'preview-run',groupId:'preview-group',sessionId:'preview-session',gameSessionId:'preview-game',phase:pk?(voting?'pk_voting':'pk_speaking'):mode==='vote'||mode==='finished'?'voting':'speaking',round:1,attempt:1,host:{actorId:'host',displayName:'主持人'},players,seatOrder:players.map(p=>p.actorId),turnOrder:players.map(p=>p.actorId),nodeActorMap:{'node-a':'a','node-human':'human','node-c':'c','node-d':'d','node-e':'e','node-f':'f','node-host':'host'},currentViewerActorId:'human',rules:{speechMaxChars:25,forbidOwnWord:true},publicHistory:[],voteCandidates:players.filter(p=>p.actorId!=='human').map(p=>({...p,eligible:true})),autoRefresh:false,style:{height:'100%'}};
if(pk){
 Object.assign(params,{pkCandidates:['human','c'],turnOrder:voting?players.map(p=>p.actorId):['human','c'],nodeActorMap:voting?params.nodeActorMap:{'node-human':'human','node-c':'c','node-host':'host'},voteHistory:[{round:1,stage:'regular',votes:[{seatNumber:1,displayName:'话痨小满',text:'我投2号'},{seatNumber:2,displayName:'你',text:'我投3号'},{seatNumber:3,displayName:'稳健老陈',text:'我投2号'},{seatNumber:4,displayName:'戏精阿浪',text:'我投3号'},{seatNumber:5,displayName:'和事佬阿和',text:'我投2号'},{seatNumber:6,displayName:'逻辑控林工',text:'我投3号'}],counts:[{seatNumber:2,votes:3},{seatNumber:3,votes:3}]}]});
}
const response=(data:unknown)=>new Response(JSON.stringify({code:20000,data}),{headers:{'content-type':'application/json'}});
globalThis.fetch=async(url,init)=>{if(init?.method==='POST'){submitted=true;return response({accepted:true})}const path=new URL(String(url),location.href).pathname;if(path.endsWith('/graph'))return response({run:{run_id:'preview-run',status:mode==='finished'?'completed':'running'},nodes:[{node_id:'node-a',status:'running'},{node_id:'node-human',status:'ready'},{node_id:'node-c',status:'pending'},{node_id:'node-d',status:'pending'},{node_id:'node-e',status:'completed'},{node_id:'node-f',status:'pending'},{node_id:'node-host',status:'completed'}].map(node=>mode==='finished'||mode==='bubbles'?{...node,status:'completed'}:mode==='markers'&&node.node_id!=='node-a'?{...node,status:'completed'}:node)});if(path.endsWith('/pending-human-nodes'))return response(mode==='observe'||mode==='finished'||mode==='bubbles'||mode==='markers'||submitted?[]:[{node_id:'node-human',attempt:1,instruction:'[UNDERCOVER_UI_CONTEXT_V1]'+JSON.stringify(voting?{action:'vote',round:1,seatNumber:2,allowAbstain:!pk}:{action:'speech',round:1,seatNumber:2,word:'苹果',maxChars:25,forbidOwnWord:true})+'[/UNDERCOVER_UI_CONTEXT_V1]'}]);if(path.endsWith('/messages'))return response([]);const nodeId=path.split('/').at(-1);const seat=players.findIndex(player=>`node-${player.actorId}`===nodeId)+1;const text=(mode==='bubbles'||mode==='markers')&&seat?`${seat}号的线索：我通常会在忙碌的一天结束之后用到它，具体细节还要再想一想。`:nodeId==='node-host'?(mode==='finished'?'🎉 游戏结束！平民胜利！\n\n🏆 终局揭秘\n平民词：苹果 · 卧底词：梨\n\n最后一轮，大家从描述的细节里找到了破绽。\n话痨小满是本局卧底，其余玩家为平民。\n\n感谢各位来到隐秘圆桌，下局再见。':pk?'你（2号）和稳健老陈（3号）最高票并列，进入 PK。各补充发言后，所有人只投 PK 玩家，禁止弃权。':'第一轮，六个人都在。请按顺序发言。'):nodeId==='node-e'?'我觉得这个东西很常见。':undefined;return response({node:{node_id:nodeId,run_id:'preview-run',status:nodeId==='node-a'?'running':'completed',artifact_text:text,completed_at:seat===bubbleSeat?100:seat}})};
const root = createRoot(document.getElementById('root')!);
if (query.get('theme') === 'line') {
  // Let reviewers advance a stable panel instance without running bots.
  void import('./fixtures/notebook.mjs').then(({ notebookScenario, scenes }) => {
    const nav = document.querySelector('nav')!;
    const picker = document.createElement('select');
    picker.setAttribute('aria-label', '演练阶段');
    for (const [key, label] of Object.entries(scenes)) picker.add(new Option(String(label), key));
    picker.add(new Option('重新投票', 'revote'));
    picker.value = mode === 'revote' || Object.hasOwn(scenes, mode) ? mode : 'speech';
    document.body.className = 'line';
    nav.replaceChildren('模拟对局　/　回到现场　', picker);
    function render() {
      const current = picker.value;
      const fixture = current === 'revote' ? notebookScenario('vote', 2) : notebookScenario(current);
      const data = fixture.params;
      if (current === 'revote') {
        data.openingAnnouncement = '本轮之前的票作废，请重新投票。';
      }
      if (current !== 'speech') {
        const lines = ['下雨时才想起它。','我会记得把它带回来。','长短不一。','我在意它合起来有多长。','经常落在车上。','出门会带着。'];
        data.publicHistory.push({ round: 2, stage: 'regular', speeches: data.players.map((p, i) => ({ ...p, text: lines[i] })) });
      }
      if (current === 'pk-vote' || current === 'out') {
        data.publicHistory.push({ round: 2, stage: 'pk', speeches: [
          { ...data.players[1], text: '我更在意用完放在哪里。' },
          { ...data.players[5], text: '人多的时候要小心。' },
        ] });
      }
      if (current.startsWith('pk') || current === 'out') {
        data.voteHistory = [{ round: 2, stage: 'regular', votes: [], counts: [2,6].map(seatNumber => ({ seatNumber, votes: 3 })) }];
      }
      globalThis.fetch = fixture.fetch;
      root.render(<div className="frame" style={{width,height}}><UndercoverGamePanel {...data}/></div>);
    }
    picker.onchange = render;
    render();
  });
} else {
  root.render(<div className="frame" style={{width,height}}><UndercoverGamePanel {...params}/></div>);
}

if (location.hash === '#night') {
  const observer = new MutationObserver(() => {
    const toggle = Array.from(document.querySelectorAll<HTMLButtonElement>('button[aria-pressed]'))
      .find(button => button.textContent === '夜宴');
    if (toggle) {
      observer.disconnect();
      toggle.click();
    }
  });
  observer.observe(document.getElementById('root')!, { childList: true, subtree: true });
}
