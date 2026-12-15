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
run route remains in the existing public/OCB auth shell.

Visual entry points (all render the actual current source, not copied HTML):

- `/runs/notification-test-run`: real **RunDetail**; expand **通知结果**, then use
  the existing **钉钉通知** tab. Summary, DAG, tabs and execution table unchanged.
- `/panel`: real DingTalk NotificationPanel; business snapshot plus old audit.
  Matching `notificationId` audit is intentionally present in the mock response
  and must appear only once as the business record.
- `/node`: real NotificationNodeDetails.
- `/editor-fixture`: real NodePropertyPanel with a notification selected.

Business snapshots live only in the supplied `NodeExecution.output_json` at
`.notification`, exactly as serialized by the existing tracker. There are no
business-notification list/detail mocks, no notification store, and no standalone
notification route. The `/panel` mock fetches only existing delivery audit, while
`/node` reads its local node props without fetching. Editor preview is unchanged.

Append `?state=empty` or `?state=error` to `/node`, `/panel` or the run URL for
missing-output or malformed-output notices. Neither state implies sent/failed.
Append `?state=forbidden` or `?state=loading` to the **run URL only** to exercise
the existing run API's permission error/loading boundary; standalone component
fixtures are synthetic component previews, not access-control acceptance tests.
Unknown receipt and accepted receipt are both visible in ready mode even though
the node succeeded: node completion does not imply per-target acceptance,
terminal delivery or reading. Data uses synthetic IDs/names only. Main may use
CUA for screenshots; no real service access is necessary to start this fixture.
