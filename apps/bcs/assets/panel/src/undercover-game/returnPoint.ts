import { useEffect, useRef, useState } from 'react';
import type { UndercoverGamePanelParams, UndercoverGameViewModel } from './types';

// Four positions per round: speech, vote, PK speech, PK vote.
export const stepOf = (round: number, pk: boolean, vote: boolean) => round * 4 + (pk ? 2 : 0) + Number(vote);
export const stepName = (step: number) => '第 ' + Math.floor(step / 4) + ' 轮' +
  (step % 4 >= 2 ? ' · PK' : '') + (step % 2 ? ' · 投票' : ' · 发言');

export interface LineMark { step: number; attempt: number; keys: string[] }

const persistedThemes = new Set(['notebook', 'ledger', 'mosaic', 'radio', 'night', 'accessible-high-contrast']);

// The singlebox UMD loader remounts on a change of payload. Persist only
// an explicit theme selection and numeric read positions in this tab.
// The room is the default. Its selection removes the stored preference.
function valid(m: LineMark) {
  return Number.isSafeInteger(m?.step) && m.step >= 4 && Number.isSafeInteger(m.attempt) && m.attempt > 0 &&
    Array.isArray(m.keys) && m.keys.length <= 1024 && m.keys.every(k => typeof k === 'string' && /^[0-9./]+$/.test(k));
}

async function storageKey(p: UndercoverGamePanelParams, input = '') {
  if (!p.currentViewerActorId || !window.crypto?.subtle) return '';
  const scope = JSON.stringify([p.groupId, p.gameSessionId ?? p.sessionId, p.currentViewerActorId, input]);
  const bytes = await window.crypto.subtle.digest('SHA-256', new TextEncoder().encode(scope));
  return (input ? 'avernet.closed.1.' : 'avernet.line.1.') + btoa(String.fromCharCode(...new Uint8Array(bytes)));
}

// Rejections belong to the input, regardless of which theme next mounts.
// Re-read before dispatch as an older mount may have received a late 409.
export function useRejectedInput(p: UndercoverGamePanelParams, id: string) {
  const [slot, setSlot] = useState({ id: '', key: '' });
  useEffect(() => {
    if (!id) return;
    let live = true;
    void storageKey(p, id).catch(() => '').then(key => {
      if (live) setSlot({ id, key });
    });
    return () => { live = false; };
  }, [id]);
  const key = slot.id === id ? slot.key : '';
  function closed() {
    try { return Boolean(key && window.sessionStorage.getItem(key)); }
    catch { return false; }
  }
  function reject() {
    try { if (key) window.sessionStorage.setItem(key, '1'); } catch { /* The in-memory receipt still applies. */ }
  }
  return { reject, checking: !!id && slot.id !== id, closed };
}

export function useReturnPoint({params: p, actors}: UndercoverGameViewModel) {
  const [theme, choose] = useState('');
  const [mark, setMark] = useState<LineMark>();
  const slot = useRef('');
  const step = stepOf(p.round, p.phase.startsWith('pk_'), p.phase.includes('vot'));

  // GamePanel is keyed by this same scope. Resolve it before mounting an
  // action, so a returning player never sees the previous input flash.
  useEffect(() => {
    let live = true;
    async function restore() {
      const key = await storageKey(p);
      if (!live || !key) return;
      slot.current = key;
      const stored = window.sessionStorage.getItem(slot.current);
      if (!stored) return;
      const saved = JSON.parse(stored);
      if (persistedThemes.has(saved)) return choose(saved);
      if (saved !== null && !valid(saved)) return;
      choose('line');
      if (saved) setMark({ step: saved.step, attempt: saved.attempt, keys: saved.keys });
    }
    void restore().catch(() => {}).finally(() => { if (live) choose(current => current || 'room'); });
    return () => { live = false; };
  }, []);

  // The host publishes history by stage and seat without the speech attempt.
  // If we witness a replacement, forget the old live-to-history aliases.
  useEffect(() => {
    if (!mark || step !== mark.step || step % 2) return;
    const keys = mark.keys.filter(key => {
      if (!key.startsWith(step + '/')) return true;
      if (p.attempt !== mark.attempt) return false;
      const seat = Number(key.split('/')[1]);
      const node = actors.find(a => 'seatNumber' in a.actor && a.actor.seatNumber === seat)?.node;
      return !node || mark.keys.includes(step + '.' + p.attempt + '/' + seat + '.' + (node.attempt ?? 0));
    });
    if (keys.length !== mark.keys.length) setMark({ ...mark, keys });
  }, [step, p.attempt, mark, actors]);

  useEffect(() => {
    if (!slot.current || !theme || theme === 'room') return;
    try {
      const value = theme === 'line' ? mark ?? null : theme;
      window.sessionStorage.setItem(slot.current, JSON.stringify(value));
    } catch { /* Use the in-memory mark when storage is blocked or full. */ }
  }, [theme, mark]);

  function setTheme(next: string) {
    setMark(undefined);
    if (next === 'room') {
      try { if (slot.current) window.sessionStorage.removeItem(slot.current); } catch { /* Storage is optional. */ }
    }
    choose(next);
  }
  return { theme, setTheme, mark, setMark, step };
}
