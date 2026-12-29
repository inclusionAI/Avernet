import React from 'react';
import { createRoot } from 'react-dom/client';
import UndercoverGamePanel from '../../src/undercover-game/UndercoverGamePanel';
import { notebookScenario, scenes } from './fixtures/notebook.mjs';

const query = new URLSearchParams(location.search);
const selector = document.querySelector<HTMLSelectElement>('#scenes')!;
const frame = document.getElementById('frame')!;
const root = createRoot(frame);

for (const [mode, label] of Object.entries(scenes)) selector.add(new Option(String(label), mode));
for (const [param, css, fallback] of [['width', '--w', 760], ['height', '--h', 960]] as const) {
  const size = Math.max(280, Math.min(1200, Number(query.get(param)) || fallback));
  document.documentElement.style.setProperty(css, `${size}px`);
}

let activated = query.get('theme') === 'room';
const observer = new MutationObserver(() => {
  if (activated) return;
  const toggle = [...frame.querySelectorAll('button')].find(b => b.textContent === '无障碍大字');
  if (toggle && toggle.getAttribute('aria-pressed') !== 'true') {
    activated = true;
    toggle.click();
    observer.disconnect();
  }
});
observer.observe(frame, { childList: true, subtree: true });

function renderScene() {
  const fixture = notebookScenario(selector.value);
  globalThis.fetch = fixture.fetch;
  root.render(<UndercoverGamePanel {...fixture.params} />);
}

selector.value = Object.hasOwn(scenes, query.get('mode') ?? '') ? query.get('mode')! : 'speech';
selector.onchange = renderScene;
renderScene();
