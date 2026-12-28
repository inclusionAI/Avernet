import styled, { css } from 'styled-components';

// Night Radio reuses the dark chassis and paints the receiver and workflow.
export const nightRadioChrome = css`
&[data-panel-theme="radio"]{
--a:#f2b65c;--m:#6de3c1;--l:#273b4d;--t:#e7f0f4;--u:#8da4b3;--r:#ff7d78;
color:var(--t);background:radial-gradient(ellipse at 90% 0,#1b3142,transparent 52%),#090f16;border-top:4px solid var(--a);
header h1{color:var(--a)}
header button[aria-pressed="true"]{background:var(--a);color:#081017}
}
[data-panel-theme="radio"][data-layout="narrow"]{padding:12px}
`;

export const NightRadioShell = styled.div`
display:flex;flex-direction:column;gap:8px;min-height:100%;
.radio-top,.channels,.receiver,[data-region="radio-workflow"]{border:1px solid var(--l);border-radius:8px;padding:8px}
.radio-top{display:flex;align-items:center;gap:10px;
 h2{margin:0;color:var(--a)}
 p{margin:0}
}
.dial{flex:0 0 42px;height:42px;line-height:38px;text-align:center;border:2px solid var(--a);border-radius:50%;color:var(--m)}
.banner{margin:0;padding:5px 8px;border-left:3px solid var(--a);font-size:12px}
.radio-console{display:grid;grid-template-columns:minmax(128px,.85fr) minmax(0,1.35fr);gap:8px}
.channels{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px}
.channel{white-space:pre-line;padding:4px 7px;text-align:left;border:1px solid var(--l);border-radius:5px;background:#0b141d;color:var(--t);font:inherit;font-size:11px}
.channel[aria-pressed="true"]{background:#f2b65c22;border-color:var(--a)}
.receiver{min-width:0;
 h3{margin:0 0 5px}
}
.clue,.empty{margin:0 0 5px;padding:8px 10px;overflow-wrap:anywhere}
.clue{border-left:3px solid var(--m)}
[data-region="radio-workflow"]{
 h3{margin:0 0 5px;color:var(--a);font-size:11px}
 .flow,.step ul{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:3px}
 .node{display:flex;flex-direction:column;padding:2px 4px;border:1px solid var(--l);border-top:2px solid var(--l);border-radius:4px;font-size:10px}
 .node[data-node-status="running"]{border-top-color:var(--a)}
}
[data-layout="narrow"] &{.radio-console{grid-template-columns:1fr}.channels{grid-template-columns:1fr}}
`;
