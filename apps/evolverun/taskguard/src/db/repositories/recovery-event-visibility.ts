// Reserved by the public run-recovery launch-evidence contract. Do not use
// this filter in readers of the private recovery journal itself.
export const ORDINARY_FLOW_EVENT_SQL =
  "LOWER(event_type) NOT IN (?, ?) AND LOWER(event_id) NOT LIKE ? AND LOWER(event_id) NOT LIKE ?";

export const ORDINARY_FLOW_EVENT_PARAMS = [
  "run_recovery_launch_registered",
  "run_recovery_retry_granted",
  "cortex-launch-origin:v1:%",
  "cortex-retry-granted:v1:%",
] as const;
