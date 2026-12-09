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

## Run and detail pages

- Expand a notification node in the existing execution table to see its saved
  message snapshot and **all** recipient targets, including those without receipts.
- The existing **钉钉通知** tab adds the same persisted business records alongside
  legacy approval/lifecycle audit. Audit items with the same `notificationId` are
  omitted, without changing unrelated legacy audit/query/resend behavior.
- The notification's `/notifications/:id` link opens a read-only detail page in
  the normal existing authenticated application shell. No approval/reject,
  resend, or mark-read controls are provided for business notifications in v1.

Business records come from `workflow_notifications` and
`notification_deliveries`, not from inferred log events or clicks:

| Read API | Envelope |
| --- | --- |
| `GET /api/runs/:flowId/notifications` | `{ notifications: DTO[] }` |
| `GET /api/notifications/:id` | `{ notification: DTO }` |

Run/node readers share the same list/query identity. Frozen snapshot data remains
the displayed message even if workflow configuration later changes. Platform
acceptance is not terminal delivery or reading evidence. Pending/sending,
accepted, partial, rejected and unknown are displayed separately; without
independent evidence, delivery and reading stay **unknown**. Opening a detail or
an HTTP 2xx does not mark anything delivered/read. There is no automatic resend.

The node expansion, run tab and detail page provide **刷新通知记录**, a GET-only
refresh of saved records (never resend or query platform read status). Use it to
update an initially empty or pending/sending result without reopening the page.
Refresh is disabled during an in-flight read. Duplicate snapshot targets or
contradictory delivery identity/key records in a successful HTTP response are
read errors, not a partial display that could conceal a rejected target.

Loading, no saved records, and read failures are distinct. An empty business list
does not add a second large empty panel to historical runs. All reads enforce
existing run ACL: being a recipient alone grants no run access. The detail page
shows an explicit permission error on HTTP 403, not a success or an empty record;
401 and 404 are also explicit. A failed refresh hides cached business content.

## Assembly and schema

See [host and schema integration](notification-integration.md) before enabling
these APIs in a host. Web migration170 is additive and does not reuse the
published subworkflow snapshot versions147/148. Source availability and the
isolated fixture do not establish host mounting, runtime support or deployment.

## Local visual fixture

The [isolated fixture](../e2e/notification-preview/README.md) renders actual source
components with synthetic mock GET responses only. It is not an authentication
or integrated-host acceptance test, and performs no sends or real service calls.
