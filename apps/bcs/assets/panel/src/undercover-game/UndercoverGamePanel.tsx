import React, { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent } from 'react';
import styled from 'styled-components';
import { ApiRequestError, fetchNodeDetail, fetchPendingHumanNodes, fetchRunGraph, respondToHumanNode } from './api';
import { parsePrivateActionContext, serializeVoteAbstain, serializeVoteTarget, unicodeLength, validateSpeech } from './actionContext';
import { DEFAULT_POLLING_INTERVAL, PanelParamsError, normalizePanelParams } from './contracts';
import { completedMappedNodes, normalizeCurrentRoundUpstream, publicEventFromNodeDetail } from './currentRound';
import { NightBanquetScene } from './NightBanquetScene';
import { Workflow } from './Workflow';
import { RoomScene } from './RoomScene';
import { ReturnLine } from './ReturnLine';
import { useRejectedInput, useReturnPoint, type LineMark } from './returnPoint';
import { lineChrome } from './returnLineStyle';
import { NotebookScene } from './NotebookScene';
import { NightRadioScene } from './NightRadioScene';
import { notebookChrome } from './notebookStyle';
import { nightRadioChrome } from './nightRadioStyle';
import { TribunalLedgerScene } from './TribunalLedgerScene';
import { ledgerChrome } from './tribunalLedgerStyle';
import { EvidenceMosaicScene } from './EvidenceMosaicScene';
import { mosaicChrome } from './evidenceMosaicStyle';
import { AccessibleScene } from './AccessibleScene';
import { accessibleChrome } from './accessibleStyle';
import { GameOverDialog } from './GameOverDialog';
import { fetchPublicGameResult, publicGameResultView, type PublicGameResult } from './publicResult';
import { gameResult } from './gameResult';
import { roomComposition, type RoomComposition } from './sceneLayout';
import { assignBotAppearances } from './appearance';
import { atlasUrls, botSprite } from './assets';
import { stateLabels } from './visualState';
import { eligibleVoteCandidates, normalizeUndercoverGameViewModel } from './viewModel';
import type { PanelAction, PlayerActor, PlayerState, PublicOutputEvent, StateMachineNodeDetailResponse, UndercoverGamePanelParams, UndercoverGamePanelProps, UndercoverGameViewModel } from './types';

const Container = styled.section`
 position:relative;isolation:isolate;box-sizing:border-box;display:flex;flex-direction:column;
 height:100%;min-height:0;width:100%;overflow:hidden;padding:16px;color:#edf0f6;
 background:radial-gradient(ellipse at top right,#263246 0,transparent 55%),#131923;
 font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;
 font-size:13px;line-height:1.5;color-scheme:dark;
 *,*::before,*::after{box-sizing:border-box}
 button,textarea,input,summary{&:focus-visible{outline:2px solid #94dfcb;outline-offset:3px}}
 button{transition:background .16s,border-color .16s;touch-action:manipulation}
 summary{cursor:pointer;color:#bdc9dc} input{accent-color:#eac18b}
 ::-webkit-scrollbar{width:4px} ::-webkit-scrollbar-thumb{background:#435064;border-radius:8px}
 &[data-layout="narrow"]{padding:12px}
 &[data-layout="narrow"][data-action-active="true"] [data-room-composition="narrow"]{min-height:58px;[data-room-layer="table"],[data-region="room-caption"]{display:none}}
 ${notebookChrome}
 ${lineChrome}
 ${ledgerChrome}
 ${nightRadioChrome}
 ${accessibleChrome}
 ${mosaicChrome}
 &[data-panel-theme="night"]{background:linear-gradient(#442336,#141521);
   summary,h1{color:#ffda93}
   .flow,.step ul{display:flex;gap:5px;flex-wrap:wrap;padding:0;list-style:none}
   .node{display:grid;background:#281a27;border:1px solid #866546;padding:4px 7px;border-radius:5px}
   .node[data-node-status=running],.node[data-node-status=ready]{border-color:#ffdb88;color:#ffdb88}
   .node[data-node-status=completed]{color:#96e4d1}
   [data-region=panel-scene]>[role=status]{padding:2px 6px;margin:0 0 2px}
   header[data-game-content]{padding-bottom:6px}
   &[data-layout=narrow] header[data-game-content]{
     h1{font-size:19px;margin:0}
     progress{margin-top:2px}
     nav button{padding:4px 8px;min-height:32px}
   }
   nav [aria-pressed=true]{background:#f5cb88;color:#321626}
   &:not([data-short]) [data-region=panel-scene]{container:night-view / size}
   &[data-action-active=true] [data-region=action-dock]{flex-basis:min(41%,290px);margin-top:6px}
   [data-region=dock-header],[data-region=dock-footer]{padding:5px 10px}
   [data-region=dock-header] [data-turn-label]{display:none}
   [data-region=dock-body]{padding:2px 10px}
   [role=radiogroup]{grid-template-columns:repeat(auto-fit,minmax(115px,1fr));gap:4px}
   [role=radiogroup] label{padding:4px;gap:4px;min-height:32px}
   [role=radiogroup] span[aria-hidden]{display:none}
   [data-region=dock-body]>div{gap:4px}
   [data-region=dock-body] [data-private-word]{padding:2px 6px}
   textarea{min-height:46px;padding:4px 8px}
   [data-region=action-dock]{background:#2b2032}
   [data-region=dock-footer]{background:#1f1828}
 }

 header[data-game-content] > nav { display:flex;gap:4px;flex-wrap:wrap }
 &[data-layout=narrow] header[data-game-content] > nav {
   display:grid;grid-template-columns:1fr 1fr;
   button { min-height:30px;padding:2px 6px;font-size:12px }
   button:last-child:nth-child(odd) { grid-column:1/-1 }
 }
 /* In very short hosts, let all themes scroll past the action dock. */
 &[data-short][data-layout][data-panel-theme] {
   overflow-y:auto;overscroll-behavior:contain;
   [data-region=panel-scene] { flex:none;overflow:visible }
   [data-region=action-dock] { flex:none;max-height:none }
 }
 @media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
`;
const Header=styled.header`flex:0 0 auto;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:2px 0 14px;>div{min-width:0;flex:1}`;
const Scene=styled.div`min-height:0;flex:1 1 auto;overflow:auto;overscroll-behavior:contain;padding:0 3px 4px 0;`;
const Title=styled.h1`margin:2px 0 8px;font-size:23px;font-weight:750;letter-spacing:.03em;line-height:1.3;`;
const Eyebrow=styled.div`color:#d9b788;font-size:9px;font-weight:650;letter-spacing:.18em;`;
const Meta=styled.div`color:#a9b6c9;font-size:11px;line-height:1.6;`;
const Phase=styled.span`display:inline-block;margin-right:8px;padding:2px 8px;border:1px solid #526050;border-radius:6px;color:#edd2a9;background:#d5b57c12;font-size:11px;letter-spacing:0;`;
const Progress=styled.progress`display:block;width:100%;height:3px;margin-top:9px;border:0;border-radius:8px;overflow:hidden;background:#303b4c;accent-color:#d8b583;&::-webkit-progress-bar{background:#303b4c}&::-webkit-progress-value{background:#d8b583;border-radius:8px}`;
const Button=styled.button`flex-shrink:0;cursor:pointer;border:1px solid #ecc897;border-radius:8px;min-height:36px;padding:8px 13px;color:#25231f;background:#eac18b;font:inherit;font-size:12px;font-weight:650;white-space:nowrap;&:hover:not(:disabled){background:#f5d7ad}&:disabled{cursor:not-allowed;opacity:.45}`;
const SecondaryButton=styled(Button)`color:#b8c6d9;background:transparent;border-color:#3d4b60;&:hover:not(:disabled){background:#2d3b4e;border-color:#7c8ba1}`;
const Notice=styled.div`margin:8px 0;padding:10px 12px;border:1px solid #465047;border-radius:8px;color:#d7dccc;background:#c7cd9e09;font-size:12px;line-height:1.65;overflow-wrap:anywhere;`;
const ErrorBox=styled(Notice)`border-color:#9b555b;color:#ffd6d6;background:#3d2334;`;
const Dock=styled.section<{ $expanded:boolean }>`flex:0 0 ${p=>p.$expanded?'min(58%,430px)':'auto'};min-height:${p=>p.$expanded?'170px':'0'};max-height:${p=>p.$expanded?'min(58%,430px)':'180px'};display:flex;flex-direction:column;overflow:hidden;margin-top:12px;border:1px solid ${p=>p.$expanded?'#b6976f':'#354355'};border-radius:12px;background:#1d2735;box-shadow:0 -8px 24px #080d1826;`;
const DockHead=styled.div`flex:0 0 auto;display:flex;flex-wrap:wrap;justify-content:space-between;gap:5px 10px;align-items:center;padding:12px 14px 8px;`;
const DockForm=styled.form`display:flex;flex:1 1 auto;min-height:0;flex-direction:column;`;
const DockBody=styled.div`flex:1 1 auto;min-height:0;overflow-y:auto;overscroll-behavior:contain;padding:4px 14px 10px;>${Notice}{margin:0;border:0;padding:0;background:transparent}`;
const DockFooter=styled.div`flex:0 0 auto;display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:9px 14px;border-top:1px solid #344154;background:#19222f;`;
const DockTitle=styled.h2`margin:2px 0 0;font-size:15px;font-weight:650;`;
const Grid=styled.div`display:grid;gap:10px;`;
const TextArea=styled.textarea`width:100%;min-height:84px;resize:vertical;border:1px solid #56657b;border-radius:8px;padding:12px;color:#edf0f6;background:#131c29;font:inherit;line-height:1.7;&::placeholder{color:#8392a9}`;
const Candidates=styled.div`display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;`;
const Candidate=styled.label<{ $selected:boolean }>`display:flex;gap:8px;align-items:center;min-width:0;overflow-wrap:anywhere;border:1px solid ${p=>p.$selected?'#eac18b':'#3a485c'};border-radius:9px;padding:10px;background:${p=>p.$selected?'#eac18b15':'#232f40'};font-size:12px;cursor:pointer;`;
const Word=styled.div`display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:10px 12px;border:1px dashed #a58b66;border-radius:8px;background:#eac18b0b;font-size:14px;`;
const Small=styled.div`color:#aab9ce;font-size:11px;line-height:1.6;`;
const History=styled.ol`margin:8px 0;padding-left:20px;font-size:12px;line-height:1.75;li{padding:3px 0;overflow-wrap:anywhere}`;
const ModalBackdrop=styled.div`position:absolute;inset:0;z-index:1000;display:grid;place-items:center;overflow:hidden;padding:12px;background:#080d18bf;backdrop-filter:blur(5px);`;
const Modal=styled.div`width:min(560px,100%);max-height:calc(100% - 24px);overflow:auto;border:1px solid #68735f;border-radius:14px;padding:18px;background:#1f2b3b;box-shadow:0 16px 50px #0006;`;
const Detail=styled.dl`display:grid;grid-template-columns:76px 1fr;gap:12px;font-size:12px;dt{color:#aab9ce}dd{margin:0;overflow-wrap:anywhere}`;

const LABELS=stateLabels;
// A response body or network exception can echo the private instruction.
// Classify it before saving the error shared by all themes.
const detailFailure='发言内容加载失败，请重试';
function errorMessage(e:unknown){
 if(e instanceof ApiRequestError&&e.status){
   if(e.status>=200&&e.status<300)return '游戏接口未返回 JSON，请检查副屏 API 地址及反向代理配置';
   return '请求失败（HTTP '+e.status+'），请重试';
 }
 return e instanceof Error&&e.message===detailFailure?detailFailure:'请重试';
}
function deadlineText(value?:number){if(!value)return '从容思考，留意场上发言';const s=Math.max(0,Math.ceil((value-Date.now())/1000));return s<=0?'已到期':`剩余 ${Math.floor(s/60)}:${String(s%60).padStart(2,'0')}`;}
function byteLength(value:string){return typeof TextEncoder!=='undefined'?new TextEncoder().encode(value).length:unescape(encodeURIComponent(value)).length;}
function transitionText(params:UndercoverGamePanelParams,status:string){if(status==='failed'||status==='aborted')return params.phase.includes('vot')?'本阶段未正常完成，投票中断，请等待主持人处理。':'本阶段未正常完成，请刷新或告诉主持人卡住了。';if(params.phase.toLowerCase().includes('speak'))return '本轮发言已结束，主持人正在打开投票。';if(params.phase.toLowerCase().includes('vot'))return '投票已收齐，主持人正在计票或准备下一轮。';return '主持人正在准备下一阶段。';}
function InvalidPanel({error,className,style}:{error:string;className?:string;style?:CSSProperties}){return <Container className={className} style={style}><ErrorBox role="alert"><strong>面板参数无效</strong><br/>{error}</ErrorBox></Container>}

function outputForGraphNode(detail: StateMachineNodeDetailResponse, params: UndercoverGamePanelParams, nodeId: string, attempt: number) {
  if (detail.node.node_id !== nodeId || (detail.node.attempt ?? 1) !== attempt) return undefined;
  if (detail.node.status && detail.node.status !== 'completed') return undefined;
  const event = publicEventFromNodeDetail(detail, params);
  // BCS numbers the initial execution zero. Preserve its identity across a retry.
  if (event && event.attempt !== attempt) {
    return { ...event, attempt, identity: [params.gameSessionId ?? 'phase', params.runId, nodeId, attempt].join(':') };
  }
  return event;
}

// A surviving ballot keeps its checked radio as the keyboard entry point.
// A new attempt has no selection, so focus its first eligible option.
function voteFocus(root?: Element | null) {
 return root?.querySelector<HTMLInputElement>('[name="vote-choice"]:checked')
   ?? root?.querySelector<HTMLInputElement>('[name="vote-choice"]');
}

function GamePanel({params,customInterval,className,style,onInteraction,onAction}:{params:UndercoverGamePanelParams;customInterval:boolean;className?:string;style?:CSSProperties;onInteraction?:UndercoverGamePanelProps['onInteraction'];onAction?:UndercoverGamePanelProps['onAction']}){
 const [graph,setGraph]=useState<Awaited<ReturnType<typeof fetchRunGraph>>>(); const [pending,setPending]=useState<Awaited<ReturnType<typeof fetchPendingHumanNodes>>>([]); const [resolvedEvents,setResolvedEvents]=useState<PublicOutputEvent[]>([]); const [loading,setLoading]=useState(true); const [refreshing,setRefreshing]=useState(false); const [error,setError]=useState<string|null>(null); const [selected,setSelected]=useState<string|null>(null); const [detail,setDetail]=useState<StateMachineNodeDetailResponse|null>(null); const [speech,setSpeech]=useState(''); const [vote,setVote]=useState(''); const [confirmed,setConfirmed]=useState(false); const [actionError,setActionError]=useState<string|null>(null); const [revealed,setReveal]=useState<object>(); const [composition,setComposition]=useState<RoomComposition>('wide'); const [recovery,setRecovery]=useState<'idle'|'sending'|'accepted'|'failed'|'unavailable'>('idle');
 const rootRef=useRef<HTMLElement|null>(null); const requestRef=useRef<AbortController|null>(null); const snapshotRef=useRef<{runId:string;model:UndercoverGameViewModel;stamp:string;changed:number;read:number}|null>(null);
 const foreground=useRef(false); const inputRef=useRef<HTMLTextAreaElement|null>(null); const closeRef=useRef<HTMLButtonElement|null>(null); const returnFocusRef=useRef<HTMLElement|null>(null); const focusedActionRef=useRef(''); const recoverySendingRef=useRef(false); const outputCacheRef=useRef(new Map<string,PublicOutputEvent>()); const outputRequestsRef=useRef(new Map<string,Promise<PublicOutputEvent|undefined>>()); const pollTimerRef=useRef<number|null>(null); const pollGenerationRef=useRef(0);
 const [publishedResult,setPublishedResult]=useState<{runId:string;value:PublicGameResult}|null>(null);
 const [resultError,setResultError]=useState<{message:string;blocking:boolean}|null>(null);
 const publicResultRef=useRef<PublicGameResult|undefined>(undefined); const terminalResultPolls=useRef(0);
 const resolveOutputs=useCallback(async(g:Awaited<ReturnType<typeof fetchRunGraph>>,c:AbortController)=>{
   const voting=params.phase.includes('vot');
   const receipts:PublicOutputEvent[]=[];
   await Promise.all(completedMappedNodes(g.nodes??[],params).map(async node=>{
     const attempt=node.attempt??1;
     const key=`${params.runId}:${node.node_id}:${attempt}`;
     if(outputCacheRef.current.has(key))return;
     // Derive public receipts from this graph only. A retried node may
     // stop being complete. The ballot payload stays at BCS.
     const actorId=params.nodeActorMap[node.node_id];
     if(voting&&actorId!==params.host.actorId){
       receipts.push({
         identity:`${params.gameSessionId??'phase'}:${key}`,runId:params.runId,
         nodeId:node.node_id,actorId,attempt,text:'已投票',pending:false,timestamp:node.completed_at,
       });
       return;
     }
     let request=outputRequestsRef.current.get(key);
     if(!request){
       request=fetchNodeDetail(params.apiBaseUrl??'',params.runId,node.node_id,c.signal)
         .then(d=>outputForGraphNode(d,params,node.node_id,attempt))
         .then(event=>{
           if(event&&!c.signal.aborted)outputCacheRef.current.set(key,event);
           return event;
         }).catch(e=>{
           if(e instanceof Error&&e.name==='AbortError')throw e;
           throw new Error(detailFailure);
         }).finally(()=>outputRequestsRef.current.delete(key));
       outputRequestsRef.current.set(key,request);
     }
     await request;
   }));
   return [...receipts,...outputCacheRef.current.values()].filter(event=>event.runId===params.runId);
 },[params]);
 const refresh=useCallback(async(initial=false,probe=false,onReady?:()=>void):Promise<boolean>=>{
   requestRef.current?.abort();
   const c=new AbortController();
   requestRef.current=c;
   if(initial)setLoading(true);
   else if(!probe)setRefreshing(true);
   try{
     const last=snapshotRef.current;
     const base=params.apiBaseUrl??'';
     const graphRequest=fetchRunGraph(base,params.runId,c.signal);
     // A foreground probe reads only graph status. Reuse that response on
     // change. Pending inputs and late results still get a full periodic read.
     const stampOf=(g:Awaited<typeof graphRequest>)=>JSON.stringify([
       g.run.run_id,g.run.status,...(g.nodes??[]).map(n=>[n.node_id,n.status,n.attempt]),
     ]);
     if(probe){
       const graph=await graphRequest;
       if(c.signal.aborted||stampOf(graph)===last?.stamp)return false;
     }
     const [g,p]=await Promise.all([graphRequest,fetchPendingHumanNodes(base,params.runId,c.signal)]);
     // A mismatched graph cannot replace the last good view or release a mark.
     if(g.run.run_id!==params.runId)throw new Error('Unexpected run');
     const outputs=await resolveOutputs(g,c);
     let finale=publicResultRef.current;
     let finaleError:{message:string;blocking:boolean}|null=null;
     if(params.resultFile&&!finale){
       try{finale=await fetchPublicGameResult(params,c.signal)}
       catch(e){
         if(c.signal.aborted)return false;
         finaleError={message:'结算结果加载失败：'+errorMessage(e),blocking:!(e instanceof ApiRequestError&&e.retryable)};
       }
     }
     if(requestRef.current!==c||c.signal.aborted)return false;
     publicResultRef.current=finale;
     setPublishedResult(finale?{runId:params.runId,value:finale}:null);
     setResultError(finaleError);
     const model=normalizeUndercoverGameViewModel(params,g,p,[],outputs);
     const stamp=stampOf(g);
     const read=Date.now();
     snapshotRef.current={runId:params.runId,model,stamp,read,changed:stamp===last?.stamp?last.changed:read};
     setError(null);setGraph(g);setPending(p);setResolvedEvents(outputs);
     onReady?.();
     if(!model.terminal)terminalResultPolls.current=0;
     return model.terminal&&(!params.resultFile||Boolean(finale)||++terminalResultPolls.current>=5);
   }catch(e){
     if(e instanceof Error&&e.name==='AbortError')return false;
     if(requestRef.current===c){foreground.current=false;setError(errorMessage(e))}
     return false;
   }finally{
     if(requestRef.current===c){requestRef.current=null;setLoading(false);setRefreshing(false)}
   }
 },[params,resolveOutputs]);
 useEffect(()=>{
   const generation=++pollGenerationRef.current;
   if(pollTimerRef.current!==null)window.clearTimeout(pollTimerRef.current);
   requestRef.current?.abort();
   outputCacheRef.current.clear();outputRequestsRef.current.clear();
   publicResultRef.current=undefined;terminalResultPolls.current=0;
   setError(null);setPublishedResult(null);setResultError(null);setResolvedEvents([]);
   setSpeech('');setVote('');setConfirmed(false);setShowWord(false);setActionError(null);setCancelKey('');
   focusedActionRef.current='';
   let sampledVotes=0;
   let midpoint=false;
   const schedule=()=>{
     if(!params.autoRefresh||generation!==pollGenerationRef.current)return;
     const recent=snapshotRef.current;
     // Only the new theme's default cadence can speed up. Back off when
     // hidden, stalled, failed, terminal or configured by the host.
     const fast=foreground.current&&!document.hidden&&recent!==null&&!recent.model.terminal&&Date.now()-recent.changed<8000;
     // An increase in votes earns one extra graph check between polls.
     // The next half-step returns to the regular one-second grid.
     const votes=recent?.model.completedTurns??0;
     const extra=fast&&!midpoint&&params.phase.includes('vot')&&votes>sampledVotes
       &&Date.now()-recent.changed<2000;
     const half=fast&&(midpoint||extra);
     if(!midpoint)sampledVotes=Math.max(sampledVotes,votes);
     midpoint=extra;
     pollTimerRef.current=window.setTimeout(async()=>{
       if(generation!==pollGenerationRef.current)return;
       if(requestRef.current||(extra&&(!foreground.current||document.hidden))){schedule();return}
       const probe=Boolean(fast&&foreground.current&&!document.hidden&&Date.now()-recent.read<DEFAULT_POLLING_INTERVAL);
       if(!await refresh(false,probe))schedule();
     },half?500:fast?1000:params.pollingInterval);
   };
   void refresh(true).then(terminal=>{if(!terminal)schedule()});
   return()=>{
     pollGenerationRef.current+=1;
     if(pollTimerRef.current!==null)window.clearTimeout(pollTimerRef.current);
     pollTimerRef.current=null;
     requestRef.current?.abort();
   };
 },[params.runId,params.phase,params.attempt,params.round,params.currentAction?.nodeId,params.currentAction?.type,params.currentAction?.actorId,params.autoRefresh,params.pollingInterval,params.sessionId,params.gameSessionId,params.currentViewerActorId,params.resultFile,params.host.actorId,params.apiBaseUrl]);
 const currentGraph=graph?.run.run_id===params.runId?graph:undefined;
 const model=useMemo(()=>normalizeUndercoverGameViewModel(params,currentGraph,currentGraph?pending:[],[],currentGraph?resolvedEvents:[]),[params,currentGraph,pending,resolvedEvents]); const fallback=snapshotRef.current?.runId===params.runId?snapshotRef.current.model:null; const snapshot=error?(fallback??model):model;
 const currentResult=publishedResult?.runId===params.runId&&publishedResult.value.gameSessionId===(params.gameSessionId??params.sessionId)&&publishedResult.value.hostActorId===params.host.actorId&&publishedResult.value.round===params.round&&publishedResult.value.attempt===params.attempt?publishedResult.value:undefined;
 // A published verdict can precede run closure. Keep the graph for
 // inspection without offering stale turns after a verdict or failure.
 const shown=useMemo<UndercoverGameViewModel>(()=>({...snapshot,actors:snapshot.actors.map(actor=>{
   if((snapshot.terminal||error||currentResult)&&['active_speech','action_required','waiting_for_vote','retrying'].includes(actor.state))
     return {...actor,state:'waiting' as const};
   if(actor.state==='active_speech'&&snapshot.params.phase.includes('vot'))
     return {...actor,state:'waiting_for_vote' as const};
   return actor;
 })}),[snapshot,error,currentResult]);
 const {theme,setTheme:chooseTheme,mark,setMark,step}=useReturnPoint(shown);
 const A11Y='accessible-high-contrast';
 const notebook=theme==='notebook', ledger=theme==='ledger', line=theme==='line', night=theme==='night', radio=theme==='radio', mosaic=theme==='mosaic', a11y=theme===A11Y;
 const away=line&&Boolean(mark);
 const [returning,setReturning]=useState(false);
 const [short,setShort]=useState(false);
 const [cancelKey,setCancelKey]=useState('');
 useEffect(()=>{foreground.current=line&&!customInterval&&!error},[line,customInterval,error]);
 useEffect(()=>{
   const node=rootRef.current;
   if(!node)return;
   const classify=(width:number)=>{
     setComposition(roomComposition(width));
     setShort(node.clientHeight>0&&node.clientHeight<520);
   };
   classify(node.getBoundingClientRect().width||800);
   if(typeof ResizeObserver!=='undefined'){
     // A layout change also changes the padding. Measuring the content
     // box here would toggle narrow/medium indefinitely near a breakpoint.
     const observer=new ResizeObserver(([entry])=>classify(
       entry?.borderBoxSize?.[0]?.inlineSize||node.getBoundingClientRect().width||entry?.contentRect.width||800
     ));
     observer.observe(node,{box:'border-box'});
     return ()=>observer.disconnect();
   }
   const handler=()=>classify(node.getBoundingClientRect().width||window.innerWidth);
   window.addEventListener('resize',handler);
   return ()=>window.removeEventListener('resize',handler);
 },[loading,theme]);
 const input=params.currentViewerActorId&&shown.pendingHumanActorId===params.currentViewerActorId?shown.pendingHumanNode:undefined;
 const revealToken=useMemo(()=>({}),[input?.instruction,theme]);
 const showWord=revealed===revealToken;
 const setShowWord=(visible:boolean)=>setReveal(visible?revealToken:undefined);
 const node=currentGraph?.nodes.find(n=>n.node_id===input?.node_id);
 const deadline=input?.timeout_deadline_ms??params.currentAction?.deadlineAt??params.deadlineAt;
 const parsed=useMemo(()=>parsePrivateActionContext(input?.instruction),[input?.instruction]);
 const actionKind=parsed.context?.action??params.currentAction?.type??(params.phase.includes('vot')?'vote':'speech');
 const actionKey=input?`${params.runId}:${input.node_id}:${input.attempt??node?.attempt??0}:${params.attempt}:${actionKind}`:'';
 // A poll can temporarily lose the pending item. Only a different input
 // identity can start a new submission, even when the rejection arrived late.
 type Receipt = 'sending' | 'sent' | 'expired';
 const [receipts,setReceipts]=useState<Record<string,Receipt|undefined>>({});
 const stage=JSON.stringify([params.runId,params.phase,params.attempt]);
 const stageRef=useRef(stage);
 useEffect(()=>{stageRef.current=stage;setReceipts({})},[stage]);
 const record=(value?:Receipt)=>{
   if(stageRef.current===stage)setReceipts(previous=>({...previous,[actionKey]:value}));
 };
 const receipt=receipts[actionKey];
 const rejected=useRejectedInput(params,actionKey);
 const stale=receipt==='expired'||rejected.closed()||Boolean(input&&deadline&&deadline<=Date.now());
 const submitting=receipt==='sending';
 // A reply acknowledges only the individual node. Let a later
 // interruption or lost connection replace the waiting message in every dock.
 const submitted=!shown.terminal&&!error&&(actionKey?receipt==='sent':Object.values(receipts).includes('sent'));
 const currentKey=useRef(actionKey);
 const [draftKey,setDraftKey]=useState(actionKey);
 useEffect(()=>{
   if(currentKey.current===actionKey)return;
   currentKey.current=actionKey;setDraftKey(actionKey);
   setSpeech('');setVote('');setConfirmed(false);setShowWord(false);setActionError(null);setCancelKey('');
 },[actionKey]);
 useEffect(()=>{
   if(!deadline||!actionKey||receipt||deadline-Date.now()>2147483647)return;
   const timer=window.setTimeout(()=>record('expired'),Math.max(0,deadline-Date.now()));
   return ()=>window.clearTimeout(timer);
 },[deadline,actionKey,receipt]);
 const ctx=parsed.context;
 const viewer=params.players.find(x=>x.actorId===params.currentViewerActorId);
 const eliminated=Boolean(viewer&&(viewer.alive===false||viewer.eliminated||viewer.state==='eliminated'));
 // A theme change cannot make a stale pending item actionable.
 const invalid=Boolean(input && (shown.terminal || !viewer || eliminated || viewer.isHuman===false ||
   !node || !['running','ready'].includes(node.status??'') || !params.turnOrder.includes(viewer.actorId) ||
   (params.currentAction && (params.currentAction.nodeId!==input.node_id || params.currentAction.actorId!==viewer.actorId || params.currentAction.type!==actionKind)) ||
   (input.run_id!=null && input.run_id!==params.runId) ||
   (input.attempt!=null && node.attempt!=null && input.attempt!==node.attempt) ||
   (ctx && (ctx.round!==params.round || ctx.seatNumber!==viewer.seatNumber ||
     (ctx.action==='vote')!==params.phase.includes('vot')))));
 const action=invalid||error||returning||rejected.checking||draftKey!==actionKey?undefined:input;
 useEffect(()=>{if(error||invalid||stale)setShowWord(false)},[error,invalid,stale]);
 const pk=params.phase.startsWith('pk_'); const phaseLabel=(pk?'PK ':'')+(params.phase.toLowerCase().includes('vot')?'投票':'发言');
 const allowAbstain=!pk&&(parsed.context?.action!=='vote'||parsed.context.allowAbstain);
 const upstream=useMemo(()=>normalizeCurrentRoundUpstream(action?.upstream_artifacts,params),[action?.upstream_artifacts,params]);
 useEffect(()=>{
   if(!theme||away||!action||submitted||stale||focusedActionRef.current===actionKey)return;
   focusedActionRef.current=actionKey;
   (actionKind==='speech'?inputRef.current:voteFocus(rootRef.current))?.focus();
 },[actionKey,actionKind,stale,submitted,action,away,theme]);
 // The host can publish the verified result before the final run closes.
 // Only the legacy prose fallback needs a completed run.
 const result=useMemo(()=>currentResult?publicGameResultView(currentResult,params):resultError?.blocking?undefined:gameResult(shown),[currentResult,params,resultError,shown]);
 const [dismissedGame,setDismissedGame]=useState<string|null>(null);
 const resultKey=params.gameSessionId??params.sessionId;
 const showResult=Boolean(result&&dismissedGame!==resultKey);
 useEffect(()=>{if(showResult)setSelected(null)},[showResult]);
 const actors=shown.actors.filter(a=>a.kind==='player'); const host=shown.actors.find(a=>a.kind==='host'); const appearances=useMemo(()=>assignBotAppearances(params.seatOrder),[params.seatOrder]); const candidates=useMemo(()=>eligibleVoteCandidates(params.voteCandidates).filter(c=>c.actorId!==params.currentViewerActorId&&(!pk||params.pkCandidates?.includes(c.actorId))),[params.voteCandidates,params.currentViewerActorId,pk,params.pkCandidates]); const selectedActor=shown.actors.find(a=>a.actor.actorId===selected);
 // A seat dialog must not undo the graph-only ballot policy.
 const ballotDetail=selectedActor?.kind==='player'&&params.phase.includes('vot');
 const startedAt=ballotDetail?selectedActor.node?.started_at:detail?.node.started_at;
 useEffect(()=>{
   if(ballotDetail||!selectedActor?.node?.node_id){setDetail(null);return}
   const c=new AbortController();
   void fetchNodeDetail(params.apiBaseUrl??'',params.runId,selectedActor.node.node_id,c.signal)
     .then(setDetail).catch(()=>setDetail(null));
   return()=>c.abort();
 },[params.apiBaseUrl,params.runId,selectedActor?.node?.node_id,ballotDetail]);
 useEffect(()=>{if(!selectedActor)return;const handler=(event:KeyboardEvent)=>{if(event.key==='Escape'){event.preventDefault();setSelected(null);window.setTimeout(()=>returnFocusRef.current?.focus(),0)}};window.addEventListener('keydown',handler);return()=>window.removeEventListener('keydown',handler)},[selectedActor]);
 const openDetail=(id:string,type:'select-actor'|'select-bubble',element:HTMLElement)=>{returnFocusRef.current=element;setSelected(id);onInteraction?.({type,actorId:id,runId:params.runId});window.setTimeout(()=>closeRef.current?.focus(),0)}; const closeDetail=()=>{setSelected(null);window.setTimeout(()=>returnFocusRef.current?.focus(),0)};
 const submit=async(event:FormEvent)=>{event.preventDefault();if(away||!action||submitting||submitted||stale||result||parsed.error||currentKey.current!==actionKey)return;if(rejected.closed()||(deadline&&deadline<=Date.now())){record('expired');return}let content:string;let interactionAction:'speech'|'vote'|'abstain';if(actionKind==='vote'){if(!confirmed||!vote){setActionError(allowAbstain?'请选择一位可投玩家或弃权，并确认选择。':'请选择一位 PK 玩家，并确认选择。');return}if(vote==='__abstain__'?!allowAbstain:!candidates.some(c=>c.actorId===vote)){setActionError('请选择合法投票对象。');return}content=vote==='__abstain__'?serializeVoteAbstain():serializeVoteTarget(vote);interactionAction=vote==='__abstain__'?'abstain':'vote'}else{const ctx=parsed.context?.action==='speech'?parsed.context:undefined;const max=ctx?.maxChars??params.rules.speechMaxChars??25;const valid=validateSpeech(speech,max,ctx?.word,ctx?.forbidOwnWord??params.rules.forbidOwnWord);if(!valid.valid){setActionError(valid.error==='empty'?'发言内容不能为空。':valid.error==='too_long'?`发言不能超过 ${max} 个字。`:'发言不能包含你自己的词。');return}if(byteLength(speech.trim())>(params.maxResponseBytes??65536)){setActionError('发言超过传输大小限制。');return}content=speech.trim();interactionAction='speech'}
   const generation=pollGenerationRef.current;
   record('sending');
   setActionError(null);
   try {
     await respondToHumanNode(params.apiBaseUrl??'',params.runId,action.node_id,content);
   } catch(e) {
     const conflict=e instanceof ApiRequestError && e.conflict;
     if(conflict)rejected.reject();
     record(conflict?'expired':undefined);
     if(generation!==pollGenerationRef.current||currentKey.current!==actionKey)return;
     if(conflict)void refresh(false);
     else setActionError('提交失败，请刷新后重试。');
     return;
   }
   record('sent');
   if(generation!==pollGenerationRef.current||currentKey.current!==actionKey)return;
   setSpeech('');setVote('');setConfirmed(false);
   onInteraction?.({type:'submit-human-input',actorId:params.currentViewerActorId,nodeId:action.node_id,runId:params.runId,action:interactionAction});
   await refresh(false);
 };
 const recover=async()=>{if(recoverySendingRef.current)return;if(!onAction){setRecovery('unavailable');return}if(typeof window.confirm==='function'&&!window.confirm('确认告诉主持人“卡住了”？'))return;recoverySendingRef.current=true;setRecovery('sending');try{const actionPayload:PanelAction={type:'send_message',content:'卡住了'};await onAction(actionPayload);setRecovery('accepted');onInteraction?.({type:'recovery',runId:params.runId})}catch{setRecovery('failed')}finally{recoverySendingRef.current=false}};
 if(!theme||loading&&!fallback&&theme==='room')return <Container><Notice>正在加载游戏房间…</Notice></Container>;
 const recoveryControls=<><SecondaryButton type="button" onClick={()=>void recover()} disabled={recovery==='sending'}>{recovery==='sending'?'正在通知…':'告诉主持人卡住了'}</SecondaryButton>{recovery==='accepted'&&<Small role="status">主持人已收到“卡住了”。</Small>}{recovery==='unavailable'&&<Small role="status">当前面板没有可用的主持人消息桥。</Small>}{recovery==='failed'&&<Small role="alert">通知失败，请稍后重试或回到聊天发送“卡住了”。</Small>}</>;
 const voteOpening=!result&&params.phase.toLowerCase().includes('vot')&&params.openingAnnouncement&&graph?.run.run_id===params.runId&&shown.status==='running'?(graph.nodes.some(node=>node.node_id==='vote_start'&&node.status==='completed')?params.openingAnnouncement:'主持人正在开启投票，请稍候。'):null;
 const terminalCopy=result?'本局已结束，点击「查看终局」重温主持人的公开复盘。':shown.terminal?transitionText(params,shown.status):null;
 const TableScene=night&&actors.length===6?NightBanquetScene:RoomScene;
 const active=Boolean(!result&&action&&!submitted&&!stale&&!parsed.error);
 const jump=(region:string)=>{
   const target=rootRef.current?.querySelector<HTMLElement>('[data-region="'+region+'"]');
   target?.focus({preventScroll:true});
   target?.scrollIntoView?.({block:'start'});
 };
 // Switching themes also leaves the recap. Keep its checkpoint until a
 // successful read, so a shortcut cannot revive an unchecked ballot.
 const resume=(themeAfter?:string)=>{
   const finish=()=>themeAfter?chooseTheme(themeAfter):setMark(undefined);
   // Check before remounting the input. A hidden tab may have missed
   // the deadline or an entire attempt while its timers were throttled.
   // This explicit action also checks manual mode, without starting a poll.
   if(!shown.terminal||error){
     focusedActionRef.current='';
     setReturning(true);
     // Discard the read position only after the latest full read succeeds.
     // Failed and superseded requests leave the recap available for retry.
     void refresh(false,false,finish).finally(()=>setReturning(false));
     return;
   }
   finish();
   window.setTimeout(()=>{
    const root=rootRef.current;
    root?.querySelector('[data-region="panel-scene"]')?.scrollTo?.(0,0);
    const dock=root?.querySelector('[data-region="action-dock"]');
    (dock?.querySelector('textarea')??voteFocus(dock)??dock?.querySelector<HTMLElement>('[data-result-trigger]')??root?.querySelector<HTMLElement>('.signal button'))?.focus();
   });
 };
 const onMark=(next?:LineMark)=>{
   setShowWord(false);
   if(next)setMark(next);else resume();
 };
 const setTheme=(next:string)=>{
   if(returning)return;
   setShowWord(false);setCancelKey('');
   if(away)resume(next);else chooseTheme(next);
 };
 const onPanelKeyDown=(e:React.KeyboardEvent)=>{
   if(e.key==='Escape'&&!selectedActor&&!showResult&&!away&&actionKind==='vote'&&action&&!submitting&&!submitted&&(vote||confirmed)){
     e.preventDefault();setVote('');setConfirmed(false);setActionError(null);setCancelKey(actionKey);
   }
 };
 return <Container ref={rootRef} className={className} style={style} data-layout={composition} data-short={short&&!showResult||undefined} data-action-active={!away&&active} data-panel-viewport="true" data-panel-theme={theme} onKeyDown={onPanelKeyDown}>
  <div aria-live="polite" style={{position:'absolute',width:1,height:1,overflow:'hidden'}}>{active&&!away&&!vote&&cancelKey===actionKey?'已取消当前投票选择':active?`轮到你${actionKind==='vote'?'投票':'发言'}`:`${shown.completedTurns}/${shown.totalTurns} 位玩家已完成`}</div>
  <Header aria-hidden={showResult||undefined} data-game-content="true"><div><Eyebrow>{night?'MIDNIGHT BANQUET':line?'RETURN LINE':notebook?'谁是卧底 · 玩家手记':ledger?'谁是卧底 · 证词台账':mosaic?'谁是卧底 · 证据拼图':radio?'谁是卧底 · 夜航电台':a11y?'谁是卧底 · 无障碍高对比大字版':'THE UNDERCOVER CLUB'}</Eyebrow><Title>{night?'夜宴':line?'回到现场':notebook?'夹页手记':ledger?'裁决台账':mosaic?'证据拼图':radio?'夜航电台':a11y?'谁是卧底 · 大字版':'谁是卧底'}</Title><Meta><Phase>第 {shown.round} 轮 · {result?'终局':phaseLabel}</Phase>{shown.completedTurns}/{shown.totalTurns} 已完成</Meta><Progress aria-label="本轮完成进度" value={shown.completedTurns} max={Math.max(1,shown.totalTurns)}/></div><nav aria-label="面板工具">
   <SecondaryButton type="button" aria-disabled={returning||undefined} aria-pressed={notebook} onClick={()=>setTheme(notebook?'room':'notebook')}>夹页手记</SecondaryButton>
   <SecondaryButton type="button" aria-disabled={returning||undefined} aria-pressed={ledger} onClick={()=>setTheme(ledger?'room':'ledger')}>裁决台账</SecondaryButton>
   <SecondaryButton type="button" aria-disabled={returning||undefined} aria-pressed={mosaic} onClick={()=>setTheme(mosaic?'room':'mosaic')}>证据拼图</SecondaryButton>
   <SecondaryButton type="button" aria-disabled={returning||undefined} aria-pressed={radio} onClick={()=>setTheme(radio?'room':'radio')}>夜航电台</SecondaryButton>
   <SecondaryButton type="button" aria-disabled={returning||undefined} aria-pressed={a11y} onClick={()=>setTheme(a11y?'room':A11Y)}>无障碍大字</SecondaryButton>
   <SecondaryButton type="button" aria-disabled={returning||undefined} onClick={()=>setTheme(line?'room':'line')}>{line?'返回圆桌':'回到现场'}</SecondaryButton>
   <SecondaryButton type="button" aria-disabled={returning||undefined} aria-pressed={night} onClick={()=>setTheme(night?'room':'night')}>夜宴</SecondaryButton>
   {line&&composition==='narrow'&&<SecondaryButton type="button" onClick={()=>jump('workflow')}>看协作 ↓</SecondaryButton>}
   <SecondaryButton type="button" aria-label="刷新游戏状态" onClick={()=>{onInteraction?.({type:'refresh',runId:params.runId});void refresh(false)}} disabled={refreshing}>{refreshing?'同步中':'↻ 刷新'}</SecondaryButton></nav></Header>
  <Scene aria-hidden={showResult||undefined} data-game-content="true" data-region="panel-scene">
  {error&&<ErrorBox role="alert">刷新失败：{line?'请重试':error}。{fallback?'显示上次同步的状态。':''}</ErrorBox>}{resultError&&<ErrorBox role="alert">{line?'终局加载失败':resultError.message}。请刷新重试。</ErrorBox>}{terminalCopy&&(!line||!result)&&<Notice role="status">{terminalCopy}</Notice>}{!line&&voteOpening&&<Notice role="status">{voteOpening}</Notice>}
  {night&&<details key={params.runId}><summary>本轮协作流程</summary><Workflow model={shown} graph={currentGraph}/></details>}
  {line?<ReturnLine step={step} key={resultKey} model={shown} graph={currentGraph} finished={Boolean(result)} active={active} expired={!shown.terminal&&(invalid||stale)} offline={Boolean(error)} checking={returning} mark={mark} onMark={onMark} announcement={voteOpening} onTop={composition==='narrow'?()=>jump('return-line'):undefined}/>:notebook?<NotebookScene key={resultKey} model={shown} graph={currentGraph} finished={Boolean(result)}/>:ledger?<TribunalLedgerScene key={resultKey} model={shown} graph={currentGraph} finished={Boolean(result)}/>:mosaic?<EvidenceMosaicScene key={resultKey} model={shown} graph={currentGraph} finished={Boolean(result)}/>:radio?<NightRadioScene key={resultKey} model={shown} graph={currentGraph} finished={Boolean(result)}/>:a11y?<AccessibleScene key={resultKey} model={shown} graph={currentGraph} finished={Boolean(result)} showHostOutput={params.display?.showHostOutput!==false} onOpen={openDetail}/>:<TableScene pkCandidates={params.pkCandidates} finished={Boolean(result)} composition={composition} actors={actors} host={host} currentViewerActorId={params.currentViewerActorId} voting={params.phase.toLowerCase().includes('vot')} showHostOutput={params.display?.showHostOutput!==false} onOpen={openDetail}/>}
  {!line&&params.voteHistory?.length?<details data-region="vote-history"><summary>查看已公布票面</summary>{params.voteHistory.map(r=><div key={`${r.round}-${r.stage}`}><strong>第 {r.round} 轮 · {r.stage==='pk'?'PK 投票':'常规投票'}</strong><History>{r.votes.map(v=><li key={v.seatNumber}>{v.seatNumber}号 {v.displayName}：{v.text}</li>)}</History><Small>{r.counts.length?r.counts.map(c=>`${c.seatNumber}号 ${c.votes}票`).join(' · '):'零有效票'}</Small></div>)}</details>:null}
  </Scene>
  {(!away||result)&&<Dock aria-hidden={showResult||undefined} data-game-content="true" $expanded={active} aria-label="玩家操作区" data-region="action-dock"><DockHead data-region="dock-header"><div><Eyebrow data-turn-label>{a11y?(result?'本局已结束':active?'轮到你操作':eliminated?'观战中':'等待他人'):line&&!active?'玩家状态':'YOUR TURN · 玩家操作'}</Eyebrow><DockTitle>{result?'本局落幕，感谢参与':submitted?'✓ 已提交，等待其他玩家':invalid||stale?'操作已过期':error||returning?'等待重新同步':action?(actionKind==='vote'?'谁最可疑？投出你的判断':pk?'轮到你 PK，补充描述或辩解':'轮到你了，描述你的词'):shown.terminal?(shown.status==='failed'||shown.status==='aborted'?'本阶段未正常完成':'本阶段已完成') :line&&eliminated?'你已出局，可继续旁观':'观察发言，寻找破绽'}</DockTitle></div>{!result&&!stale&&action&&deadline&&<Small role="status">{deadlineText(deadline)}</Small>}</DockHead>
   {result?<><DockBody data-region="dock-body"><Small>{result.title} · 第 {shown.round} 轮</Small></DockBody><DockFooter data-region="dock-footer"><Button data-result-trigger="true" type="button" onClick={()=>setDismissedGame(null)}>查看终局</Button></DockFooter></>:parsed.error?<><DockBody data-region="dock-body"><ErrorBox role="alert">{parsed.error}</ErrorBox></DockBody></>:action&&!submitted&&!stale?<DockForm onSubmit={submit}><DockBody data-region="dock-body"><Grid>{actionKind==='speech'?<>{parsed.context?.word&&<Word data-private-word><strong>你的词：</strong>{showWord?parsed.context.word:'••••'} <SecondaryButton type="button" aria-pressed={showWord} onClick={()=>setShowWord(!showWord)}>{showWord?'隐藏':'显示'}</SecondaryButton></Word>}<Small>不超过 {parsed.context?.action==='speech'?parsed.context.maxChars:params.rules.speechMaxChars??25} 个字{params.rules.bluntness?` · 本轮钝度 ${params.rules.bluntness}`:''} · 不要说出自己的词</Small>{!line&&upstream.length?<div><strong>本轮此前发言</strong><History>{upstream.map(x=><li key={`${x.nodeId}-${x.actorId}`}>{x.seatNumber}号 {x.displayName}：{x.text}</li>)}</History></div>:null}{!line&&params.publicHistory.length?<details><summary>查看历轮公开发言</summary>{params.publicHistory.map(r=><div key={`${r.round}-${r.stage??'regular'}`}><strong>第 {r.round} 轮{r.stage==='pk'?' · PK 发言':' · 常规发言'}</strong><History>{r.speeches.map(x=><li key={`${r.round}-${x.actorId}`}>{x.seatNumber}号 {x.displayName}：{x.text}</li>)}</History></div>)}</details>:null}<TextArea placeholder="说说它的特点，但别直接说出那个词…" ref={inputRef} value={speech} onChange={e=>{setSpeech(e.target.value);setActionError(null)}} aria-label="你的公开发言" disabled={submitting}/><Small>{unicodeLength(speech)} / {parsed.context?.action==='speech'?parsed.context.maxChars:params.rules.speechMaxChars??25} 字</Small></>:<><Candidates role="radiogroup" aria-label="选择投票对象">{candidates.map(c=><Candidate key={c.actorId} $selected={vote===c.actorId}><input name="vote-choice" type="radio" value={c.actorId} checked={vote===c.actorId} onChange={()=>{setVote(c.actorId);setConfirmed(false)}} disabled={submitting}/><span aria-hidden="true" style={{width:32,height:32,flex:'0 0 auto',backgroundImage:`url(\"${atlasUrls.character}\")`,backgroundSize:'256px 128px',backgroundPosition:`-${botSprite(appearances[c.actorId]??0).x}px -${botSprite(appearances[c.actorId]??0).y}px`,imageRendering:'pixelated'}}/>{c.seatNumber}号 · {c.displayName}</Candidate>)}<>{allowAbstain&&<Candidate $selected={vote==='__abstain__'}><input name="vote-choice" type="radio" value="__abstain__" checked={vote==='__abstain__'} onChange={()=>{setVote('__abstain__');setConfirmed(false)}} disabled={submitting}/>弃权</Candidate>}</></Candidates><Candidate $selected={confirmed}><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)} disabled={!vote||submitting}/>确认：{vote==='__abstain__'?'本轮弃权':candidates.find(c=>c.actorId===vote)?`投给 ${candidates.find(c=>c.actorId===vote)?.seatNumber}号 ${candidates.find(c=>c.actorId===vote)?.displayName}`:'尚未选择'}</Candidate></>}{actionError&&<ErrorBox role="alert">{actionError}</ErrorBox>}</Grid></DockBody><DockFooter data-region="dock-footer"><Button type="submit" disabled={submitting||(actionKind==='vote'&&(!vote||!confirmed))}>{submitting?'提交中…':actionKind==='vote'?'确认并投票':'提交发言'}</Button>{recoveryControls}</DockFooter></DockForm>:<><DockBody data-region="dock-body"><Notice>{invalid||stale?'操作已失效，请等待刷新后的新操作。':submitted?'提交成功，等待其他玩家和主持人。':terminalCopy??(line&&eliminated?'等待主持人公布结果。':'游戏仍在进行，操作区会在轮到你时自动切换。')}</Notice></DockBody></>}
   {!result&&(!action||submitted||stale||parsed.error)&&<DockFooter data-region="dock-footer">{recoveryControls}</DockFooter>}
  </Dock>}
  {result&&showResult&&<GameOverDialog night={night} accessible={a11y} ledger={ledger} mosaic={mosaic} line={line} notebook={notebook} radio={radio} result={result} round={shown.round} onClose={()=>setDismissedGame(resultKey)}/>} 
  {!showResult&&selectedActor&&<ModalBackdrop data-region="panel-overlay" onMouseDown={e=>{if(e.target===e.currentTarget)closeDetail()}}><Modal role="dialog" aria-modal="true" aria-label={`${selectedActor.actor.displayName} 详情`}><div style={{display:'flex',justifyContent:'space-between'}}><DockTitle>{selectedActor.actor.displayName}</DockTitle><SecondaryButton ref={closeRef} type="button" onClick={closeDetail}>关闭</SecondaryButton></div><Detail><dt>座位与身份</dt><dd>{selectedActor.kind==='host'?'主持人':`${(selectedActor.actor as PlayerActor).seatNumber}号 · ${(selectedActor.actor as PlayerActor).isHuman?'Human 玩家':'Bot 玩家'}`}</dd><dt>公开状态</dt><dd>{selectedActor.kind==='host'?'主持中':LABELS[selectedActor.state as PlayerState]}</dd><dt>最近发言</dt><dd>{selectedActor.latestOutput?.text??selectedActor.publicHistory[selectedActor.publicHistory.length-1]?.text??'暂无'}</dd></Detail>{selectedActor.publicHistory.length>0&&<><strong>公开历史</strong><History>{selectedActor.publicHistory.map((x,i)=><li key={`${x.actorId}-${i}`}>第 {params.publicHistory.find(r=>r.speeches.includes(x))?.round??'?'} 轮{params.publicHistory.find(r=>r.speeches.includes(x))?.stage==='pk'?' PK':''}：{x.text}</li>)}</History></>}<details><summary>技术详情</summary><Detail><dt>节点</dt><dd>{selectedActor.node?.node_id??'无'}</dd><dt>尝试</dt><dd>{selectedActor.node?.attempt??params.attempt}</dd><dt>状态</dt><dd>{selectedActor.node?.status??'unknown'}</dd><dt>开始时间</dt><dd>{startedAt?new Date(startedAt).toLocaleString():'未提供'}</dd></Detail></details></Modal></ModalBackdrop>}
 </Container>
}
export default function UndercoverGamePanel(props:UndercoverGamePanelProps){const normalized=useMemo(()=>{try{return{params:normalizePanelParams(props),error:null}}catch(e){return{params:null,error:e instanceof PanelParamsError||e instanceof Error?e.message:'Invalid panel parameters.'}}},[props]);if(!normalized.params)return <InvalidPanel error={normalized.error??'Invalid panel parameters.'} className={props.className} style={props.style}/>;return <GamePanel key={JSON.stringify([normalized.params.groupId, normalized.params.gameSessionId??normalized.params.sessionId, normalized.params.currentViewerActorId])} params={normalized.params} customInterval={(props.pollingInterval??props.data?.pollingInterval)!=null} className={props.className} style={props.style} onInteraction={props.onInteraction} onAction={props.onAction}/>}
