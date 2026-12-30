import type { ParticipantView } from '@/domain/collaboration/types';

export interface ParticipantClassification {
  botType: 'personal' | 'service' | 'desktop';
  stage?: 'draft' | 'verify' | 'online' | null;
}

export type ParticipantClassificationsHook = (
  participants: ParticipantView[],
) => Map<string, ParticipantClassification>;
