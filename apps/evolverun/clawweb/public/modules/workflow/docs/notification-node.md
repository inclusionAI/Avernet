# Notification node and read-only UI

The `notification` executor is an independent notification node, not an approval
or an approval wait. The Editor's **通知** node configures the title, optional
summary/fields/content, and people/groups or whole recipient templates. It does
not configure approvers, approval policies or decisions. A new node starts
incomplete; configure a title and at least one recipient before saving/deploying.

```yaml
id: notification-example
title: Notification example
version: '1'
nodes:
  - id: inform
    title: Notify result
    executor:
      type: notification
      title: Result available
      summary: The result has been saved.
      fields:
        - label: Result
          value: Complete
      content: Open the workflow run for its execution records.
      recipients:
        users:
          - empId: example-person
            name: Example recipient
        groups:
          - conversationId: example-group
            name: Example group
```

These are synthetic identifiers, not real delivery destinations. Both recipient
channels are optional, but their combined result must be nonempty and contain at
most 100 entries before runtime deduplication by target type and ID. `users` and
`groups` may each instead be a whole structured-value template such as
`"{{input.recipients}}"`, resolving to that channel's array at runtime. Mixed text
or arbitrary expressions are not supported. The Editor never resolves templates,
looks up people, sends messages or infers delivery from a valid configuration.
The complete JSON editor preserves YAML fields; invalid v1 shapes block save.

## Whole-recipient template grammar

The browser editor and shared workflow normalizer use the same transport-free
[structural parser](../shared/notification-template.ts). It accepts the existing
runner v1 author grammar exactly, without evaluating or rewriting the input:

- Path characters are ASCII letters/digits plus `_`, `.`, `@`, `-`. A path starts
  with one or more of these characters. It may continue with numeric `[0]`
  segments (including repeated brackets and leading zeroes), or `.` followed by
  another nonempty character run.
- Dot is itself a path character: `.`, `a.`, and `a[0]..` are accepted, while
  `a[0].` and `a[0].[1]` are not. These legacy boundaries are intentional.
- ECMAScript whitespace may surround the whole template. There is no whitespace
  immediately after `{{`, or before `}}` in a template without a default.
- An optional default uses whitespace-tolerant `| default:` after the path. Its
  trimmed, nonempty value must be a path, `true`/`false`, a token accepted by
  JavaScript `Number` conversion (including hex/binary/octal and Infinity), or a
  string starting and ending with the same quote character. The legacy quote
  check includes a lone quote; this is not a JavaScript string-literal parser.
  No right brace is allowed anywhere inside a default, including quoted text.
  Defaults do not introduce nested templates, operators, function calls or JSON
  arrays/objects.

All parser cursors move forward through a constant number of scans; no path
partitioning or regex backtracking is used, and valid inputs have no arbitrary
length cap. Author validation does not guarantee that a path resolves or that a
rendered default is a valid recipient array; runtime must revalidate the result.



## Execution records and read-only run UI

`notification` executes like other nodes. It does not wait for approval and has
no independent notification persistence. The existing `node_executions` row is
the source of its recorded result; no notification or delivery tables are added.

The executor returns `result` with `notificationId`, `detailUrl` (`/runs/${flowId}`),
`acceptance`, `counts`, and `notification: WorkflowNotification`. The controller
serializes that `result` directly into the lifecycle event's `outputJson`; the
existing tracker writes it to `node_executions.output_json`. In the web API's
`NodeExecution`, read `JSON.parse(node.output_json).notification`, **not**
`JSON.parse(node.output_json).result.notification`.

The `WorkflowNotification` DTO keeps `notificationId`, `flowId`, `nodeId`,
`workflowId`, `snapshot`, `createdAt`, and `deliveries`. Each delivery retains its
original `targetKey`, `targetType`, `targetId`, `targetName`, `status`, optional
`attemptId` and `receipt`, and `updatedAt` fields.

- Expand a notification node in the existing execution table to see the recorded
  snapshot and **all** recipient targets, including those without receipts.
  `NotificationNodeDetails` reads only the supplied node's output.
- The existing **钉钉通知** tab derives business notifications from the run's
  supplied node executions. It performs no separate business-notification fetch.
  It keeps legacy approval/lifecycle delivery audit, its existing API, query-read
  and confirmed-resend behavior. Duplicate audit IDs already shown as local
  business records are omitted without changing unrelated history.
- Links point to the existing `/runs/:flowId` page. There is no independent
  `/notifications/:id` page or notification detail/list API client.
- When ordinary run data is refreshed, updated node props update the snapshot.
  The tab's existing **刷新通知记录** button refreshes delivery audit only; it does
  not fetch, resend or mark read any business notification.

Frozen snapshots remain displayed even if workflow configuration later changes.
Platform acceptance is not terminal delivery or reading evidence. Pending/sending,
accepted, partial, rejected and unknown are displayed separately; without
independent evidence, delivery and reading stay **unknown**. Node success,
aggregate acceptance/counts, an HTTP 2xx, or opening the run cannot substitute for
per-target evidence. There is no automatic resend for business notifications.

Old/missing notification output explicitly displays **通知未记录，无法判断发送成功或失败**,
not inferred success or failure. Malformed/truncated output, duplicate snapshot
or delivery identities/keys, and mismatched flow/node IDs fail closed with an
invalid-record notice rather than concealing contradictory evidence. There is no
fallback to logs, a separate store, or a legacy detail request.

Access remains governed by the existing run API and authenticated application
shell. Being a recipient alone grants no run access. A failed/forbidden run read
must not display stale node snapshots. Message bodies/targets are rendered as
text within the existing run boundary, not logged; receipts keep existing
redaction. Business notifications add no approval/reject, resend or mark-read
controls.

## Local visual fixture

The [isolated fixture](../e2e/notification-preview/README.md) renders actual source
components with synthetic node execution output and existing read-only API mocks.
It retains the Editor preview and has no standalone notification-detail route.
It is not an authentication or integrated-host acceptance test, and performs no
sends or real service calls.
