import { css } from 'styled-components';

/* Swiss Signage / GOV.UK-inspired WCAG AAA light high-contrast palette:
 * Ivory #f6f5f0, white cards #fff, ink #111 (18.8:1), slate #333 (12.6:1),
 * cobalt #03a (11.1:1), teal #056 (8.5:1), forest #063 (7.5:1), crimson #911 (8.9:1). */
export const accessibleChrome = css`
  &[data-panel-theme="accessible-high-contrast"] {
    color-scheme: light;
    color: #111;
    background: #f6f5f0;
    font-size: 16px;
    line-height: 1.55;
    padding: 16px;

    [data-t="y"] { --c: #03a; --b: #eef4ff; }
    [data-t="c"] { --c: #056; --b: #ebf7fa; }
    [data-t="g"] { --c: #063; --b: #eff9f2; }
    [data-t="r"] { --c: #911; --b: #fef2f2; }
    [data-t="p"] { --c: #730; --b: #fff7e6; }

    :focus-visible { outline: 3px solid #111 !important; outline-offset: 2px !important; box-shadow: 0 0 0 6px #fb0 !important; }

    button, select, textarea { min-height: 44px; font-size: 15px; font-weight: 700; color: #111; background: #fff; border: 1.5px solid #111; border-radius: 8px; transition: none; }
    button:hover:not(:disabled) { background: #e9ecf2; }
    button:is([aria-pressed="true"], [type="submit"], [data-result-trigger]),
    [data-region="game-over-overlay"] footer button {
      color: #fff; background: #03a; border-color: #03a;
      &:hover:not(:disabled) { background: #027; border-color: #027; }
    }
    button:disabled { opacity: 1; color: #333; background: #e5e7eb; border-color: #777; }

    header[data-game-content] {
      border-bottom: 2px solid #111; padding: 0 0 10px; margin-bottom: 10px; align-items: flex-start;
      h1 { font-size: 24px; font-weight: 850; margin: 2px 0 6px; }
      div { color: #333; font-size: 14px; font-weight: 600; }
      span { color: #fff; background: #111; border: 0; border-radius: 6px; font-size: 14px; font-weight: 700; padding: 3px 10px; }
      nav button { min-height: 40px; padding: 6px 12px; &[aria-pressed="true"] { background: #111; border-color: #111; } }
    }

    summary, small { color: #333; font-size: 13px; }
    progress { height: 7px; border-radius: 99px; background: #dce1ea; accent-color: #063; &::-webkit-progress-bar { background: #dce1ea; } &::-webkit-progress-value { background: #063; } }

    [role="status"], [role="alert"], .bn { color: #111; border: 1px solid #d4d8df; border-left: 5px solid var(--c, #056); border-radius: 8px; padding: 8px 12px; font-size: 15px; background: var(--b, #ebf7fa); }
    [role="alert"] { color: #911; background: #fef2f2; border-color: #f5bcbc; border-left-color: #911; font-weight: 700; }

    [data-region="action-dock"], .workflow, [data-region="vote-history"] { background: #fff; border: 1.5px solid #c8cdd5; border-radius: 12px; }
    [data-region="action-dock"] {
      border-top: 4px solid #03a; box-shadow: 0 -4px 16px #00000014; max-height: 240px; margin-top: 10px;
      h2 { font-size: 18px; }
      div { color: #333; font-size: 14px; }
      strong { color: #111; }
      [role="radiogroup"] { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
      label {
        min-height: 46px; padding: 7px 10px; font-size: 15px; font-weight: 700; color: #111; background: #fff; border: 1.5px solid #9aa4b2; border-radius: 9px;
        &:has(:checked) { border: 2px solid #03a; background: #eef4ff; color: #03a; }
      }
      input { width: 20px; height: 20px; accent-color: #03a; flex-shrink: 0; }
      textarea { min-height: 64px; font-size: 16px; font-weight: 500; border: 2px solid #111; padding: 10px 12px; &::placeholder { color: #555; } }
    }
    [data-region="dock-header"] { padding: 10px 14px 6px; }
    [data-region="dock-body"] { padding: 6px 14px 10px; }
    &[data-action-active="true"] [data-region="action-dock"] { flex: 0 0 auto; min-height: 0; max-height: min(48%, 400px); }
    [data-region="dock-footer"] { background: #f6f5f0; border-top: 1.5px solid #d4d8df; padding: 10px 14px; }
    [data-region="vote-history"] { margin-top: 10px; padding: 10px 12px; }

    [data-region="panel-overlay"], [data-region="game-over-overlay"] { background: #00000088; }
    [data-region="panel-overlay"] > div, [data-region="game-over-overlay"] section { background: #fff; color: #111; border: 2px solid #111; border-top: 6px solid #03a; border-radius: 14px; }
    [data-region="game-over-overlay"] {
      section { container-type: inline-size; height: auto; max-height: min(560px, 100%); }
      svg { display: none; }
      header, footer { background: #fff; border-color: #e2e6ec; }
      header div { color: #03a; font-weight: 800; }
      p, small { color: #333; font-size: 15px; }
      [aria-label="终局公开复盘"] { color: #111; background: #f6f5f0; font-size: 16px; }
    }

    .hc, .seats, .seat, .workflow, .hb { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; min-width: 0; }
    .hc {
      > * { min-width: 0; }
      h2, h3 { margin: 0; font-size: 17px; font-weight: 800; }
      .priv { display: block; color: #056; font-weight: 700; }
      .bn { margin: 0; overflow-wrap: anywhere; }
      .hb { width: 100%; gap: 4px; text-align: left; cursor: pointer; b { color: #056; font-size: 14px; } }
      .bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; select { min-height: 38px; padding: 4px 10px; border-color: #9aa4b2; font-size: 14px; } }
      .workflow { padding: 12px 14px; gap: 8px; .bar { margin-bottom: 0; } }
      .tag { padding: 3px 10px; border-radius: 99px; background: var(--b, #edf0f5); color: var(--c, #111); border: 1.5px solid var(--c, #111); font-size: 12px; font-weight: 800; }
      .flow, .step ul { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
      .step {
        display: flex; align-items: center; gap: 6px; min-width: 0; max-width: 100%;
        &:not(:last-child)::after { content: "→"; color: #666; font-weight: 800; }
        &[data-parallel="true"] { display: grid; padding: 8px 10px; border-radius: 10px; border: 1.5px solid #7ec0cf; background: #f0f9fb; flex: 1 1 240px; &::after { display: none; } > small { color: #056; font-weight: 800; } }
      }
      .node {
        display: inline-flex; align-items: center; gap: 6px; padding: 5px 10px; border: 1.5px dashed #9aa4b2; border-radius: 8px; background: #f6f5f0; color: #333; font-size: 13px;
        span { font-size: 12px; font-weight: 700; }
        &[data-t] { border-style: solid; border-color: var(--c); background: var(--c); color: #fff; }
        &[data-t="g"] { background: #eff9f2; color: #063; }
      }
      .dependencies { summary { font-weight: 700; color: #03a; } ul { margin: 6px 0 0; padding-left: 18px; font-size: 13px; } }

      .seats { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
      .seat {
        padding: 10px 12px; gap: 5px; text-align: left; align-content: start; cursor: pointer; font-weight: 400;
        background: #fff; border: 1.5px solid #cfd5de; border-left: 5px solid var(--c, #9aa4b2); border-radius: 10px;
        &[data-t="y"] { background: #eef4ff; border-color: #93b4f5; border-left-color: #03a; }
        &[data-player-state="eliminated"] { background: #fdf8f8; border-style: dashed; border-left-style: solid; }
      }
      .top, .who, .tags { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
      .top { justify-content: space-between; }
      .who b { font-size: 16px; }
      .num { display: inline-grid; place-items: center; width: 26px; height: 26px; border-radius: 6px; font-style: normal; font-size: 13px; font-weight: 800; background: var(--c, #111); color: #fff; }
      .bg {
        padding: 2px 8px; border-radius: 99px; font-size: 12px; font-weight: 800; color: #333; background: #eceff4; border: 1px solid #cbd2dc;
        &[data-t] { color: #fff; background: var(--c); border-color: var(--c); }
        &[data-t="g"], &[data-t="p"] { color: var(--c); background: var(--b); }
      }
      .clue { margin: 0; font-size: 16px; font-weight: 500; overflow-wrap: anywhere; &.e { color: #555; font-size: 14px; font-weight: 400; } }
      .kbd { margin: 0; color: #555; font-size: 12px; }
    }

    &[data-layout="narrow"] {
      padding: 10px;
      header[data-game-content] { flex-direction: column; gap: 8px; h1 { font-size: 21px; } nav { flex-direction: row !important; flex-wrap: wrap; width: 100%; button { flex: 1 1 auto; padding: 6px 8px; font-size: 14px; } } }
      [data-region="action-dock"] { [role="radiogroup"] { grid-template-columns: repeat(auto-fit, minmax(125px, 1fr)); } label { padding: 6px 8px; font-size: 14px; } }
      .hc { .seats { grid-template-columns: 1fr; } .flow { flex-direction: column; align-items: stretch; } .step { width: 100%; flex: 0 0 auto; &::after { display: none; } } }
    }
  }
`;
