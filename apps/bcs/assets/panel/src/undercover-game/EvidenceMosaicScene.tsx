import React from 'react';
import { EvidenceGrid } from './EvidenceGrid';
import { MosaicBoard } from './evidenceMosaicStyle';
import type { StateMachineRunGraph, UndercoverGameViewModel } from './types';

export function EvidenceMosaicScene({ model, graph, finished }: { model: UndercoverGameViewModel; graph?: StateMachineRunGraph; finished: boolean }) {
  return <MosaicBoard data-region="evidence-mosaic" aria-label="证据拼图"><EvidenceGrid model={model} graph={graph} finished={finished} variant="mosaic" /></MosaicBoard>;
}
