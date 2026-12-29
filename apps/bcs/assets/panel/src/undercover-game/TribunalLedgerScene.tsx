import React from 'react';
import { EvidenceGrid } from './EvidenceGrid';
import { LedgerBoard } from './tribunalLedgerStyle';
import type { StateMachineRunGraph, UndercoverGameViewModel } from './types';

export function TribunalLedgerScene({ model, graph, finished }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean }) {
  return <LedgerBoard data-region="tribunal-ledger" aria-label="裁决台账"><EvidenceGrid model={model} graph={graph} finished={finished} variant="ledger" /></LedgerBoard>;
}
