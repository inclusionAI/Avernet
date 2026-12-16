export {cardConfiguration, type RecoveryAppConfigStore, type RecoveryCardConfiguration} from "../common/card-configuration.js";
export type RecoveryNotifications = { owner: boolean; group: { webhook: string; timeout_seconds: number } | null };
