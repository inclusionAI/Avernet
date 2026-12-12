/**
 * The export of one Bot, as the picker holds it between selection and add.
 *
 * A Bot is not a stored definition: its agent configuration is produced by the
 * export surface, so a picker row must know whether the export it will hand to
 * the roster actually succeeded before it lets the Bot be added.
 */
export interface BotExportData {
  document: string;
  warnings: string[];
}

/** states a picker row moves through: ticked → fetched (or refused). */
export type BotExportState =
  | { status: 'loading' }
  | { status: 'ok'; data: BotExportData }
  | { status: 'error'; message: string };

/** The export of each ticked Bot, keyed by the Bot's real id. */
export type BotExportMap = Record<string, BotExportState>;

/** The document in hand, or undefined while it loads or after it failed. */
export function exportedDocument(state: BotExportState | undefined): BotExportData | undefined {
  return state?.status === 'ok' ? state.data : undefined;
}