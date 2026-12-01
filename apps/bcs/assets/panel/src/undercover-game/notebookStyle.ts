import styled, { css } from 'styled-components';

// The notebook uses ink for text, ruled paper for records, and brass for the two clips.
export const notebookChrome = css`
  &[data-panel-theme="notebook"] {
    --ink: #203e36;
    --muted: #53655c;
    --paper: #f8f4e8;
    --rule: #c7c6b1;
    --accent: #924327;
    --serif: "Songti SC", "Noto Serif CJK SC", Georgia, serif;
    color-scheme: light;
    color: var(--ink);
    background: var(--paper);
    border: 1px solid var(--rule);
    border-top: 4px solid var(--ink);
    button:focus-visible, select:focus-visible, textarea:focus-visible, input:focus-visible, summary:focus-visible {
      outline: 3px solid var(--accent); outline-offset: 2px;
    }
    button, select, textarea { color: var(--ink); background: var(--paper); border-color: var(--rule); border-radius: 3px; }
    button:hover:not(:disabled), button[aria-pressed="true"], button[type="submit"] {
      color: var(--paper); background: var(--ink); border-color: var(--ink);
    }
    header[data-game-content] { border-bottom: 1px solid var(--ink); margin-bottom: 8px; padding-bottom: 8px; }
    header[data-game-content] h1 { font: bold clamp(22px, 5vw, 36px)/1.15 var(--serif); margin: 2px 0 4px; }
    header[data-game-content] div, summary, [data-region="action-dock"] div { color: var(--muted); }
    header[data-game-content] span { color: var(--accent); background: transparent; border-color: var(--rule); }
    progress { accent-color: var(--ink); background: var(--rule); }
    progress::-webkit-progress-bar { background: var(--rule); }
    progress::-webkit-progress-value { background: var(--ink); }
    [data-region="action-dock"] { color: var(--ink); background: #eeeedf; border-color: var(--rule); border-radius: 3px; box-shadow: none; }
    &[data-action-active="true"] [data-region="action-dock"] {
      flex: 0 1 auto; min-height: min(150px, 44%); max-height: min(48%, 340px);
    }
    [data-region="dock-body"] > div { gap: 7px; }
    [data-region="dock-footer"] { background: transparent; border-color: var(--rule); }
    [data-region="action-dock"] label, [data-region="dock-body"] strong { color: var(--ink); }
    [data-region="action-dock"] label { padding: 6px 8px; background: var(--paper); border-color: var(--rule); }
    [data-region="action-dock"] textarea { min-height: 64px; }
    [data-region="action-dock"] input { accent-color: var(--ink); }
    [data-region="action-dock"] textarea::placeholder { color: var(--muted); }
    [role="status"] { color: var(--muted); }
    [role="alert"] { color: #822c28; background: #ffebe0; }
    [data-region="game-over-overlay"] section { background: var(--paper); border: 1px solid var(--rule); color: var(--ink); border-radius: 3px; }
    [data-region="game-over-overlay"] header { border-color: var(--rule); }
    [data-region="game-over-overlay"] h2 { font-family: var(--serif); }
    [data-region="game-over-overlay"] svg { display: none; }
    [data-region="game-over-overlay"] header div, [data-region="game-over-overlay"] p,
    [data-region="game-over-overlay"] small, [aria-label="终局公开复盘"] { color: var(--muted); }
    [data-region="game-over-overlay"] footer { background: #eeeedf; }
  }
`;

export const NotebookPaper = styled.div`
  padding: 0 2px 6px;
  h2, h3 { margin: 0; color: var(--ink); font-size: 15px; }
  .reading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin: 6px 0 12px; }
  select { border: 1px solid var(--rule); max-width: 100%; font: inherit; padding: 5px; }
  .spread { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); background: #fffbee; border: 1px solid var(--rule); box-shadow: 1px 3px #d9d4bf; }
  .leaf { min-width: 0; padding: 14px; }
  .leaf + .leaf { border-left: 1px solid var(--rule); }
  .leaf label { display: flex; align-items: center; gap: 8px; }
  .leaf select { min-width: 0; font-weight: 600; }
  .clip { position: relative; width: 9px; height: 25px; border: 2px solid #9b6d40; border-radius: 7px; transform: rotate(10deg); flex-shrink: 0; }
  .clip::after { content: ''; position: absolute; inset: 5px 1px 2px; border: 1px solid #9b6d40; border-top: none; border-radius: 0 0 3px 3px; }
  blockquote, .empty { min-height: 56px; padding: 0; margin: 10px 0 7px; overflow-wrap: anywhere; background: repeating-linear-gradient(transparent 0 27px, #dcdac9 27px 28px); }
  blockquote { font: 600 19px/28px var(--serif); }
  .empty { font-size: 13px; line-height: 28px; color: var(--muted); }
  small { font-size: 11px; color: var(--muted); }
  .verdict { margin: 5px 0; padding: 5px 8px; border-left: 3px solid var(--accent); background: #eeeada; overflow-wrap: anywhere; }
  .workflow { margin-top: 17px; padding: 9px 0 0; border-top: 1px solid var(--ink); }
  .flow, .step ul { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px; }
  .dependencies { margin-top: 6px; font-size: 11px; color: var(--muted); }
  .dependencies ul { padding-left: 18px; margin: 4px 0; }
  .flow { margin-top: 7px; align-items: flex-end; gap: 7px; }
  .step { min-width: 0; max-width: 100%; }
  .step small { display: block; }
  .step:has(small) ul { padding-left: 5px; border-left: 2px solid var(--rule); }
  .node { display: flex; min-width: 38px; flex-direction: column; padding: 3px 5px; border-top: 2px dotted var(--rule); }
  .node b { font-size: 12px; }
  .node span { font-size: 10px; color: var(--muted); }
  .node[data-node-status="running"] { border-top: 2px solid var(--accent); color: var(--accent); }
  .node[data-node-status="completed"] { border-top: 2px solid var(--ink); }
  [data-layout="narrow"] & {
    .spread { grid-template-columns: 1fr; }
    .leaf { display: grid; grid-template-columns: 40% minmax(0, 1fr); align-items: start; gap: 4px 8px; padding: 8px; }
    .leaf > small { grid-column: 1 / -1; }
    .leaf label { gap: 4px; }
    .leaf + .leaf { border-left: none; border-top: 1px dashed var(--rule); }
    blockquote, .empty { min-height: 28px; margin: 0; }
  }
`;
