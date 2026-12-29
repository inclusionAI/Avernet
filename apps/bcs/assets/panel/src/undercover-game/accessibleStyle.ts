import { css } from 'styled-components';

// Light high-contrast treatment for the keyboard-first theme.
export const accessibleChrome = css`
&[data-panel-theme=accessible-high-contrast]{color:#111;background:#f6f5f0;font-size:16px;padding:16px;
[data-t=y]{--c:#03a;--b:#eef4ff}[data-t=c]{--c:#056;--b:#ebf7fa}[data-t=g]{--c:#063;--b:#eff9f2}[data-t=r]{--c:#911;--b:#fef2f2}
:focus-visible{outline:3px solid #111!important;outline-offset:2px!important;box-shadow:0 0 0 6px #fb0!important}button,select,textarea{min-height:44px;font-size:15px;font-weight:700;color:#111;background:#fff;border:1.5px solid #111;border-radius:8px}button:is([aria-pressed=true],[type=submit]){color:#fff;background:#03a;border-color:#03a}
header[data-game-content]{border-bottom:2px solid #111;padding-bottom:10px;margin-bottom:10px}header[data-game-content] h1{font-size:24px}header[data-game-content] div,summary,small{color:#333;font-size:13px}[role=status],[role=alert],.bn{color:#111;border:1px solid #c8cdd5;border-left:5px solid var(--c,#056);border-radius:8px;padding:8px 12px;background:var(--b,#ebf7fa)}[role=alert]{color:#911;background:#fef2f2}
[data-region=action-dock],.workflow{background:#fff;border:1.5px solid #c8cdd5;border-radius:12px}[data-region=action-dock]{border-top:4px solid #03a;max-height:240px}[data-region=game-over-overlay] section{background:#fff;color:#111;border:2px solid #111;border-top:6px solid #03a;border-radius:12px}
.hc,.seats,.seat,.workflow{display:grid;grid-template-columns:minmax(0,1fr)}.hc .bar,.hc .top,.hc .flow,.hc .step ul{display:flex;flex-wrap:wrap;align-items:center;gap:6px}.hc .bar,.hc .top{justify-content:space-between}.hc .workflow{padding:12px 14px}.hc .flow,.hc .step ul{list-style:none;padding:0}.hc .seats{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.hc .seat{padding:10px 12px;text-align:left;border:1.5px solid #c8cdd5;border-left:5px solid var(--c,#9aa4b2);border-radius:8px}.hc .seat[data-t=y]{background:#eef4ff;border-color:#93b4f5}.hc .seat[data-player-state=eliminated]{background:#fef2f2;border-style:dashed}.hc .who b,.hc .clue{font-size:16px}
&[data-layout=narrow]{padding:10px}&[data-layout=narrow] header[data-game-content]{flex-direction:column}&[data-layout=narrow] .seats{grid-template-columns:1fr}&[data-layout=narrow] .flow{flex-direction:column}&[data-layout=narrow] .step{width:100%}}
`;
