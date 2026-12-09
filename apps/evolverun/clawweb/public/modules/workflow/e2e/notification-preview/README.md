# Notification visual fixture (no services)

Build from `apps/evolverun/clawweb/public/modules/workflow`:

```sh
../../../node_modules/.bin/vite build --config e2e/notification-preview/vite.config.ts
```

The output is `/tmp/claw-notification-implementation-20261208/notification-preview-dist`.
Serve that directory with a loopback-only static SPA server (HTML fallback for the
paths below), e.g. on port **4188**. Main owns the local static server and CUA
screenshots. The installed Vite/React-plugin development combination currently
errors with `Missing field moduleType`; the built output does not require that
dev transform. No global dependencies or shared symlinks need changes.

No API proxy: browser fetch returns fixture envelopes only, with no network
fallback, and rejects non-GET requests. The fixture config also denies `/api`
access if used with a compatible dev environment.
This is not an integrated-app or authentication acceptance test. The production
read-only route remains in the existing public/OCB auth shell.

Visual entry points (all render the actual current source, not copied HTML):

- `/runs/notification-test-run`: real **RunDetail**; expand **通知结果**, then use
  the existing **钉钉通知** tab. Summary, DAG, tabs and execution table unchanged.
- `/panel`: real DingTalk NotificationPanel; business snapshot plus old audit.
  Matching `notificationId` audit is intentionally present in the mock response
  and must appear only once as the business record.
- `/node`: real NotificationNodeDetails.
- `/notifications/notice-1`: real read-only NotificationDetail.
- `/editor-fixture`: real NodePropertyPanel with a notification selected.

Append `?state=forbidden`, `?state=error`, `?state=loading` or `?state=empty` to
`/node`, `/panel` or `/notifications/notice-1` for permission/error/loading/empty
states. Unknown receipt and accepted receipt are both visible in ready mode;
the notification node/run is failed because an unknown target is non-retryable.
Data uses synthetic IDs/names only. Main may use CUA for screenshots; no browser
automation or real service access is necessary to start this fixture.
