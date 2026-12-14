import { isManagedConversationSection, type ConversationBotView, type ConversationSessionScope } from './types';

/** Only ordinary managed/team AgentCoding lists search their loaded rows locally. */
export function usesLocalCodingSessionSearch(view: ConversationBotView, scope: ConversationSessionScope): boolean {
  return view.bot.isAgentCodingBot === true && isManagedConversationSection(view.section) && scope === 'all';
}
