import React from 'react';
import { createRoot } from 'react-dom/client';
import UndercoverGamePanel from '../../src/undercover-game/UndercoverGamePanel';
import { notebookScenario, scenes } from './fixtures/notebook.mjs';

const query = new URLSearchParams(location.search);
const selector = document.querySelector<HTMLSelectElement>('#scenes')!;
const root = createRoot(document.getElementById('frame')!);
for (const [mode, label] of Object.entries(scenes)) selector.add(new Option(String(label), mode));
for (const [param, css, fallback] of [['width', '--w', 760], ['height', '--h', 780]] as const) {
  const size = Math.max(280, Math.min(1200, Number(query.get(param)) || fallback));
  document.documentElement.style.setProperty(css, size + 'px');
}
function renderScene() {
  const fixture = notebookScenario(selector.value);
  globalThis.fetch = fixture.fetch;
  root.render(<UndercoverGamePanel {...fixture.params} />);
  setTimeout(() => {
    const button = [...document.querySelectorAll('button')].find((item) => item.textContent === '证据拼图');
    if (button && button.getAttribute('aria-pressed') !== 'true') button.click();
  }, 60);
}
selector.value = Object.hasOwn(scenes, query.get('mode') ?? '') ? query.get('mode')! : 'speech';
selector.onchange = renderScene;
renderScene();
