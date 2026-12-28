import React from 'react';
import { createRoot } from 'react-dom/client';
import UndercoverGamePanel from '../../src/undercover-game/UndercoverGamePanel';
import { notebookScenario, scenes } from './fixtures/notebook.mjs';

const query = new URLSearchParams(location.search);
if (query.get('capture') === '1') document.body.classList.add('capture');
const selector = document.querySelector<HTMLSelectElement>('#scenes')!;
const root = createRoot(document.getElementById('frame')!);
for (const [mode, label] of Object.entries(scenes)) selector.add(new Option(String(label), mode));
for (const [param, css, fallback] of [['width', '--w', 760], ['height', '--h', 780]] as const) {
  const size = Math.max(280, Math.min(1200, Number(query.get(param)) || fallback));
  document.documentElement.style.setProperty(css, size + 'px');
}
let themed = false;
function chooseRadioTheme(attempt = 0) {
  const toggle = [...document.querySelectorAll('button')].find(button => button.textContent === '夜航电台');
  if (toggle) {
    if (toggle.getAttribute('aria-pressed') !== 'true') toggle.click();
    return;
  }
  if (attempt < 40) setTimeout(() => chooseRadioTheme(attempt + 1), 50);
}
function renderScene() {
  const fixture = notebookScenario(selector.value);
  globalThis.fetch = fixture.fetch;
  root.render(<UndercoverGamePanel {...fixture.params} />);
  if (!themed) {
    themed = true;
    setTimeout(() => chooseRadioTheme(), 50);
  }
}
selector.value = Object.hasOwn(scenes, query.get('mode') ?? '') ? query.get('mode')! : 'speech';
selector.onchange = renderScene;
renderScene();
