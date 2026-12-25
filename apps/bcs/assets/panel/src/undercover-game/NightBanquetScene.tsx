import React from 'react';
import styled from 'styled-components';
import hall from './assets/night-hall.webp?inline';
import portraits from './assets/night-seats.webp?inline';
import type { RoomSceneProps } from './RoomScene';
import { primaryOutputActor, stateLabels } from './visualState';
import type { PlayerActor, PlayerState } from './types';

const Banquet = styled.div`
  container-type:inline-size; color:#ffedc2; margin:5px auto;
  width:min(100%,max(260px,calc(135cqh - 44px)));
  @container night-view (min-height:325px){width:min(100%,calc(174cqh - 57px))}
  [role=status] ~ &{width:min(100%,max(240px,calc(135cqh - 82px)))}
  @container night-view (min-height:350px){[role=status] ~ &{width:min(100%,calc(174cqh - 106px))}}
  button{font:inherit;color:inherit;cursor:pointer}
  .hall{position:relative;isolation:isolate;aspect-ratio:1.74;background:#231427 center/100% 100% no-repeat;
    border:2px solid #a6794b;box-shadow:inset 0 0 24px #12091e}
  .seat{position:absolute;translate:-50% -50%;display:grid;justify-items:center;border:0;padding:0;
    width:16%;background:transparent;font-size:clamp(11px,2cqw,14px)}
  .face{display:block;background-size:1300% 100%;width:10cqw;max-width:80px;aspect-ratio:1;
    border:2px solid #d7a363;border-radius:50%;image-rendering:pixelated;box-shadow:0 2px 4px #140719}
  .name{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;background:#291828f5;
    padding:1px 5px;border:1px solid #af7b51;border-radius:4px;margin-top:-3px;z-index:1}
  .seat:hover .face,.seat:focus-visible .face{outline:2px solid white}
  [data-me] .name{background:#214742;border-color:#93ecd1}
  [data-active] .face{box-shadow:0 0 14px 3px #ffb447;outline:2px solid #ffecae}
  [data-pk] .name{color:#ffe492;border-color:#ffd270}
  [data-out] .face{filter:grayscale(1);opacity:.7}
  [data-out] .name{color:#ffbdae}
  .line{display:block;text-align:left;width:100%;background:#301c2e;padding:9px;border:1px solid #ae8159;overflow-wrap:anywhere}
  .bubble{position:absolute;left:2%;top:3%;width:34%;border-radius:9px;background:#ffecc6;color:#351e27;
    line-height:1.45;font-size:clamp(11px,2cqw,14px);padding:5px 8px}
  .bubble:after{content:"";position:absolute;left:16px;top:100%;border:7px solid transparent;border-top-color:#ffecc6}
  .bubble span{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  details{margin-top:12px}
  .list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px;margin-top:5px}
  .list button{font-size:12px;padding:6px}
  @container (max-width:385px){
    .hall{aspect-ratio:1.35;background-size:cover}
    .seat{width:17.5%}.face{width:13cqw}.name{padding:1px}
    .bubble{padding:3px;width:36%}
  }
  @media (prefers-reduced-motion:no-preference){
    .bubble{animation:night-arrive .22s ease-out}
    @keyframes night-arrive{from{opacity:0;transform:translateY(5px)}}
  }
`;

// 位置按公开座序分配，身份与投票选择都不参与立绘分配。
const seats = [[13,60],[31,43],[69,43],[87,60],[67,80],[33,80]];

export function NightBanquetScene({
  actors, host, currentViewerActorId, voting, showHostOutput, pkCandidates = [], onOpen, finished,
}: RoomSceneProps) {
  const speaker = voting || finished ? undefined : primaryOutputActor(actors);
  const speaking = actors.find(a => a.actor.actorId === speaker);
  const speech = speaking?.latestOutput;
  const portrait = (index: number) => <span aria-hidden="true" className="face"
    style={{backgroundImage:`url("${portraits}")`,backgroundPosition:`${index * 100 / 12}% center`}}/>;
  return <Banquet data-region="night-banquet">
    <div className="hall" style={{backgroundImage:`url("${hall}")`}}>
      {host && <button type="button" className="seat" style={{left:'50%',top:'25%'}}
        onClick={e=>onOpen(host.actor.actorId,'select-actor',e.currentTarget)}>
        {portrait(6)}<span className="name">主持人</span>
      </button>}
      {actors.map(({actor,state},i)=>{
        const {actorId,displayName,seatNumber} = actor as PlayerActor;
        const me = actorId === currentViewerActorId;
        const out = state === 'eliminated';
        const pk = pkCandidates.includes(actorId);
        const [x,y] = seats[i];
        return <button type="button" className="seat" key={actorId} data-seat={seatNumber}
          data-pk={pk || undefined} data-me={me || undefined} data-out={out || undefined}
          data-active={(!finished && (state==='active_speech'||state==='action_required')) || undefined}
          aria-label={`${seatNumber}号 · ${displayName} ${pk?'PK ':''}${stateLabels[state as PlayerState]}`}
          style={{left:x+'%',top:y+'%'}} onClick={e=>onOpen(actorId,'select-actor',e.currentTarget)}>
          {portrait(out ? i + 7 : i)}<span className="name">{seatNumber} {out?'出局':pk?'PK':me?'你':displayName}</span>
        </button>;
      })}
      {speaking && speech && !speech.pending && <button type="button" className="line bubble" key={speech.identity}
        onClick={e=>onOpen(speech.actorId,'select-bubble',e.currentTarget)}>
        <span>{(speaking.actor as PlayerActor).seatNumber}号 · {speech.text}</span>
      </button>}
    </div>
    {showHostOutput && host?.latestOutput && !host.latestOutput.pending && !voting &&
      <button type="button" className="line" onClick={e=>onOpen(host.actor.actorId,'select-bubble',e.currentTarget)}>
        主持人 · {host.latestOutput.text}
      </button>}
    <details><summary>查看六席状态</summary><div className="list">{actors.map(({actor,state})=>
      <button type="button" key={actor.actorId} className="line" onClick={e=>onOpen(actor.actorId,'select-actor',e.currentTarget)}>
        {(actor as PlayerActor).seatNumber}号 · {actor.displayName}　{stateLabels[state as PlayerState]}
      </button>)}</div></details>
  </Banquet>;
}
