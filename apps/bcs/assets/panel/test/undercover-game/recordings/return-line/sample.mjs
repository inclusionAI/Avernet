// Run this projection in the browser, e.g. page.evaluate(readPanel).
// No message text, DOM serialization, URLs, input values or run IDs.
export function readPanel() {
  const panel = [...document.querySelectorAll('[data-panel-viewport]')].at(-1);
  const line = panel?.querySelector('[data-region="return-line"]');
  const run = line ? Number(line.dataset.step) - 3 : panel ? 0 : -1;
  const nodes = Array.from(line?.querySelectorAll('[data-node-id]') ?? [], el => ({
    node_id: el.dataset.nodeId, status: el.dataset.nodeStatus,
  }));
  return { run, nodes };
}

export const states = {
  pending: 'P', ready: 'A', running: 'R', completed: 'C', failed: 'F',
  aborted: 'B', cancelled: 'X', skipped: 'S', retry_scheduled: 'T',
};

// In this game each phase runs once. Record both observed ID orders.
// A different set of nodes is an error even if statuses happen to agree.
const rank = id => id === 'vote_start' ? 0 : ['tally','collect'].includes(id) ? 100 : Number(id.split('_')[1]);
export function encode(orders, run, nodes) {
  if (!nodes.length) return '';
  const sorted = [...nodes].sort((a,b) => rank(a.node_id) - rank(b.node_id));
  const ids = sorted.map(n => n.node_id);
  if (!ids.every(id => /^(?:speak_[1-6]|vote_[1-6]|collect|vote_start|tally)$/.test(id))) return '!';
  orders[run] ??= ids;
  if (orders[run].join() !== ids.join()) return '!';
  return sorted.map(n => states[n.status] ?? '?').join('');
}

// Call on a fixed schedule, regardless of the last two observations.
// readGraph returns { run: localOrdinal, nodes } for the active BCS run.
export async function sample(start, origin, readGraph, readDOM, orders) {
  let run = 0, view = -2, server = '!', dom = '!';
  try {
    const graph = await readGraph();
    run = graph.run;
    server = encode(orders.server, run, graph.nodes);
  } catch { /* retain read errors */ }
  const readMs = Date.now() - start;
  try {
    const panel = await readDOM();
    view = panel.run;
    dom = encode(orders.dom, view, panel.nodes);
  } catch { /* retain navigation gaps */ }
  return [start - origin, readMs, Date.now() - start, run, server, view, dom];
}
