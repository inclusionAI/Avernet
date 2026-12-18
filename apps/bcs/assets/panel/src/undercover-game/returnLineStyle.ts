import { css } from 'styled-components';

export const lineChrome = css`
  &[data-panel-theme="line"] {
    --ink: #12213c;
    --blue: #224bd8;
    --rail: #c6d0dd;
    color-scheme: light;
    font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif;
    color: var(--ink);
    background: #f4f6fa;
    button, textarea, label, summary { color: var(--ink); border-color: var(--rail); background: white; }
    button { cursor: pointer; border-radius: 7px; padding: 6px 10px; white-space: nowrap; border: 1px solid var(--rail); font: inherit; font-weight: 600; }
    button:hover:not(:disabled), button[aria-pressed=true], button[type=submit] { background: var(--blue); color: white; }
    :focus-visible { outline: 3px solid #bd4500 !important; outline-offset: 1px !important; }
    input { accent-color: var(--blue); }
    header[data-game-content] {
      padding-bottom: 12px;
      div { color: var(--blue); }
      span { color: var(--ink); background: none; border: none; padding: 0; }
      h1 { font-size: 24px; margin-bottom: 3px; }
      h1::before { content: ''; display: inline-block; width: 19px; height: 19px; margin-right: 7px; background: var(--blue); border: 5px double white; border-radius: 50% 50% 50% 0; }
      progress { display: none; }
    }
    [data-region=panel-scene] > div:not(.line), [data-region=action-dock] div { color: var(--ink); border-color: var(--rail); }
    [data-region=action-dock] {
      color: var(--ink); background: white; border-color: var(--rail); box-shadow: none;
      label { padding: 7px; }
      [role=radiogroup] label { min-height: 32px; }
      [role=radiogroup] { grid-template-columns: repeat(3,minmax(0,1fr)); gap: 6px; }
      label span[aria-hidden] { display: none; }
      [data-region=dock-header] { padding: 9px 14px 6px; }
      [data-region=dock-body] > div { gap: 6px; }
      [data-region=dock-body] { scrollbar-color: #7383a1 transparent; }
      [data-region=dock-footer] button { font-size: 12px; padding: 5px 8px; }
      label:has(:checked) { background: #ecf1ff; border-color: var(--blue); }
      textarea { min-height: 54px; }
      textarea::placeholder { color: #536481; }
      [data-region=dock-footer] { background: #edf1fa; }
    }
    &[data-action-active=true] [data-region=action-dock] { flex: 0 0 auto; max-height: min(50%, 300px); }
    [role=alert] { background: #ffeece; }
    .signal {
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      background: var(--ink); color: white; padding: 12px 14px 18px; border-radius: 10px;
      strong { display: block; font-size: 20px; color: #ceff72; }
      span, b { display: block; }
      button { color: #142140; background: #ceff72; border: none; min-height: 34px; }
      button:hover:not(:disabled) { background: #e1ffac; color: var(--blue); }
    }
    .tracks { display: grid; grid-template-columns: 5fr 4fr; gap: 22px; }
    .tracks section { min-width: 0; }
    .line .stops {
      display: flex; text-align: center; background: var(--ink); color: white;
      border-radius: 0 0 10px 10px; padding: 0 8px 10px; margin: -7px 0 0;
      li { flex: 1; min-width: 0; position: relative; }
      li::before { content: ''; position: absolute; left: 0; right: 0; top: 12px; border-top: 3px solid #54627e; }
      li:first-child::before { left: 50%; }
      li:last-child::before { right: 50%; }
      b { display: block; position: relative; margin: 0 auto 4px; background: var(--ink); border-radius: 50%; border: 2px solid #8494b6; width: 27px; line-height: 23px; font-size: 14px; }
      span { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      small { color: #c6d0e1; }
      [data-stop=当前] b { border-color: #ceff72; background: #ceff72; color: var(--ink); }
      [data-stop=完成] b { background: var(--blue); border-color: #96b3ff; }
      [data-stop=出局] b { border-style: dashed; color: #ffcf91; }
    }
    .line {
      overflow-wrap: anywhere;
      h3 { font-weight: 700; display: flex; align-items: center; justify-content: space-between; margin: 14px 0 9px; font-size: 14px; }
      summary { background: none; color: var(--blue); font-weight: 650; }
      details { border-left: 3px solid var(--blue); margin-left: 6px; padding: 0 0 12px 15px; }
      details div { margin: 4px 0; }
      p { color: #495779; margin: 4px 0 10px; }
      h3 button { min-height: 28px; padding: 3px 9px; font-size: 12px; color: var(--blue); }
      .stops span { font-size: 12px; }
      summary::before { content: ''; display: inline-block; margin: 0 9px 0 -23px; width: 13px; height: 13px; border: 3px solid var(--blue); border-radius: 50%; background: white; }
      summary { list-style: none; }
      summary::after { content: ' ＋'; }
      details[open] summary::after { content: ' −'; }
      ol, ul { list-style: none; margin: 0; padding: 0; }
      .step + .step { margin-top: 6px; }
      .step + .step::before { content: ''; display: block; border-left: 2px solid var(--rail); height: 7px; margin: -6px 0 -1px 12px; }
      .step > small + ul { border-left: 2px solid var(--blue); padding-left: 6px; }
      .step > small { display: block; color: var(--blue); margin: 3px 0; }
      .node small { width: 100%; }
      .step ul { display: grid; grid-template-columns: repeat(auto-fit, minmax(85px, 1fr)); gap: 4px; }
      [data-node-status=failed], [data-node-status=retry_scheduled], .stops [data-stop=失败] b { color: #872700; background: #ffe1ba; }
      .node { display: flex; justify-content: space-between; flex-wrap: wrap; padding: 7px; border-radius: 6px; background: #e1e7f0; font-size: 12px; }
      [data-node-status=completed] { background: #d6f3e8; color: #005743; }
      [data-node-status=running], [data-node-status=ready] { color: white; background: var(--blue); }
      small { font-weight: bold; }
      .dependencies { margin-top: 12px; }
    }
    [data-region=game-over-overlay] section { color: white; background: var(--ink); border-color: var(--blue); }
    [data-region=game-over-overlay] h2 { color: #ceff72; }
    [data-region=game-over-overlay] button { background: #ceff72; }
    [data-region=game-over-overlay] svg { display: none; }
    &[data-layout=narrow] {
      nav { display: grid !important; grid-template-columns: 1fr 1fr; }
      header[data-game-content] h1 { font-size: 19px; }
      header[data-game-content] span { white-space: nowrap; display: block; }
      header[data-game-content] div { line-height: 1.3; }
      header[data-game-content] h1::before { display: none; }
      [data-region=action-dock] [role=radiogroup] { grid-template-columns: 1fr 1fr; }
      [data-region=dock-header] { padding: 6px 10px 4px; }
      [data-region=dock-header] > div:first-child > div { display: none; }
      [data-region=dock-header] h2 { font-size: 14px; }
      [data-region=dock-body] label { padding: 4px 5px; }
      [data-region=dock-body] { padding: 2px 10px 6px; }
      [data-region=dock-body] > div { gap: 4px; }
      [data-region=dock-footer] { padding: 7px 10px; }
      nav button { min-height: 27px; padding: 2px 6px; font-size: 12px; }
      .signal { padding: 10px 10px 16px; }
      .signal strong { font-size: 16px; }
      .stops small { font-size: 11px; }
      .step > small + ul { grid-template-columns: repeat(3, minmax(0,1fr)); }
      &[data-action-active=true] [data-region=action-dock] { flex-basis: min(50%, 268px); }
      /* Leave the singlebox floating control clear of live node labels. */
      .workflow { padding-right: 32px; }
      .tracks { grid-template-columns: 1fr; gap: 0; }
    }
    /* Keep short client panes usable with one scrollable surface. */
    &[data-short][data-layout][data-action-active] {
      overflow-y: auto;
      overscroll-behavior: contain;
      [data-region=panel-scene] { flex: none; overflow: visible; }
      [data-region=action-dock] { flex: none; max-height: none; }
    }
  }
`;