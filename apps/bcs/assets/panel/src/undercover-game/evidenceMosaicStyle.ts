import styled, { css } from 'styled-components';

export const mosaicChrome = css`&[data-panel-theme="mosaic"]{
  --mx-bg:#07151c;--mx-panel:#0d222b;--mx-line:#1c5862;--mx-ink:#e7fbf8;--mx-muted:#8cb8bb;--mx-accent:#54e0d0;--mx-warn:#f3b765;--mx-danger:#ff7b83;
  color:var(--mx-ink);background:radial-gradient(circle at 90% 0,#174a4c 0,transparent 42%),var(--mx-bg);border:1px solid var(--mx-line);border-top:3px solid var(--mx-accent);
  header[data-game-content]{border-bottom:1px solid var(--mx-line);margin-bottom:8px;padding-bottom:8px} header[data-game-content] h1{color:var(--mx-accent)}
  button[aria-pressed="true"]{color:#06201f;background:var(--mx-accent);border-color:var(--mx-accent)}
  [data-region="action-dock"]{background:#0b2029;border-color:var(--mx-line);box-shadow:none}
}`;

export const MosaicBoard = styled.div`
  display:grid;gap:10px;padding:4px 0 8px;
  .mosaic-bar{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px}
  h2,h3{margin:0;color:var(--mx-accent);font-size:14px;letter-spacing:.04em}
  select,.mosaic-mark{border:1px solid var(--mx-line);border-radius:999px;background:var(--mx-panel);color:var(--mx-ink);font:inherit;font-size:11px;padding:5px 9px}
  .mosaic-meta{margin:0;padding:7px 10px;border:1px solid var(--mx-line);border-radius:8px;background:#0b2730;color:var(--mx-muted);font-size:11px;line-height:1.6}
  .mosaic-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
  .mosaic-tile{position:relative;display:grid;gap:7px;min-width:0;min-height:132px;padding:10px;border:1px solid var(--mx-line);border-radius:12px;background:linear-gradient(145deg,#10303a,#0b2029);outline:none;transition:transform .16s,border-color .16s,box-shadow .16s}
  .mosaic-tile:hover{transform:translateY(-1px);border-color:#5daeb0}.mosaic-tile:focus-visible{border-color:var(--mx-accent);box-shadow:0 0 0 2px #54e0d066}
  .mosaic-tile[data-active]{border-color:var(--mx-accent);box-shadow:inset 0 0 0 1px #54e0d055}.mosaic-tile[data-out]{opacity:.6}.mosaic-tile[data-mark="s"]{border-left:4px solid var(--mx-danger)}.mosaic-tile[data-mark="t"]{border-left:4px solid #62d9a6}
  .mosaic-head{display:flex;justify-content:space-between;gap:6px;align-items:center}.mosaic-head strong{font-size:12px}.mosaic-status{color:var(--mx-muted);font-size:10px;white-space:nowrap}
  .mosaic-evidence{margin:0;min-height:42px;color:#d3efec;font-size:12px;line-height:1.65;overflow-wrap:anywhere}.mosaic-empty{color:var(--mx-muted)}
  .mosaic-mark{justify-self:start;cursor:pointer;color:var(--mx-muted);padding:4px 8px}.mosaic-mark[data-mark="s"]{color:#ffd1d4;border-color:var(--mx-danger)}.mosaic-mark[data-mark="t"]{color:#c5f9e7;border-color:#62d9a6}
  .mosaic-workflow{border-top:1px dashed var(--mx-line);padding-top:9px}.mosaic-workflow .flow,.mosaic-workflow .step ul{display:flex;flex-wrap:wrap;gap:6px;list-style:none;margin:6px 0 0;padding:0}.mosaic-workflow .node{display:flex;flex-direction:column;gap:2px;padding:5px 7px;border:1px solid var(--mx-line);border-radius:7px;background:#0b2029;color:var(--mx-muted);font-size:10px}.mosaic-workflow .node b{color:var(--mx-ink);font-size:11px}.mosaic-workflow .node[data-node-status="running"]{border-color:var(--mx-warn)}.mosaic-workflow .node[data-node-status="completed"]{border-color:#62d9a6}.mosaic-workflow .dependencies{color:var(--mx-muted);font-size:11px}
  @media (max-width:520px){.mosaic-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.mosaic-tile{min-height:124px}}
  @media (max-width:360px){.mosaic-grid{grid-template-columns:1fr}.mosaic-tile{min-height:112px}}
`;
