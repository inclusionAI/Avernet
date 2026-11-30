# Administrator Bot retirement

These are **SSO-authenticated management HTTP endpoints**, not application-only
OpenAPI operations. Only staff in `user_config.admin.super_admin` may submit or
read operations. An empty/malformed list denies access. No new administrator
list, public permission bypass, or browser feature is added.

## Request and result

`POST /api/system/bot-retirements`, with the deployment's existing authenticated
administrator session and a JSON body:

```json
{
  "bot_id": "example-bot",
  "owner_id": "current-owner",
  "reason": "Approved resource retirement"
}
```

The authenticated staff ID is the actor; body/query owner IDs are only resource
addresses. Supplying an actor in the body is rejected. The target must match the
current Owner exactly. Desktop/unknown Bot types are not supported.

HTTP **202** returns an `operation_id` and the current queue `status`, not a
completion receipt. Query `GET /api/system/bot-retirements/{operation_id}` with
the same administrator authentication, no more frequently than every 10 seconds.
Any currently authorized super-admin may query an operation in the same
tenant/environment/application. Other tasks and scopes return 404.

Statuses are `PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED`, `TIMED_OUT`. The response
also includes Bot/Owner, the original actor and reason, and the queue's last
error. `SUCCEEDED` means the existing Bot soft-delete lifecycle acknowledged
deletion and the service stage release requests were accepted. It **does not**
prove provider-side physical destruction has finished or erase historical
database records. Existing best-effort associated-data cleanup semantics remain
unchanged. Do not treat 202, a RELEASED publication or a released binding alone
as proof of physical resource reclamation.

This multi-system operation is not a transaction: a failure after offline can
leave an offline but undeleted Bot for manual review. Failure/timeout does not
roll back an accepted provider request or cancel an existing approval. Inspect
the operation and actual publication state before submitting a new attempt.

## Flow and safety boundaries

- Personal Bots call the existing deletion service directly inside the task.
- Service Bots use the existing offline approval and status transitions first.
  An approval requiring a human decision waits; rejection/cancellation fails the
  operation, and an AGREED callback's existing durable trigger owns the offline.
  The administrator is never impersonated as the Owner to skip approval.
- After offline, the task explicitly releases recorded online/verify/eval stage
  bindings using the strict retryable destroy path. A provider/storage exception
  retries under the queue's backoff; missing resource metadata fails closed.
  It then deletes through the existing draft-deletion lifecycle.
- First-Bot, digital-employee, identity-inheritance and ownership-handoff
  protections remain. Creation/restart and publication intermediate states are
  refused rather than forcibly rewritten. A service history without a draft,
  verifying or successful publication requires manual review; the operation does
  not fabricate a draft for a failed/orphaned publication.
- Source PK and current Owner are rechecked at each delivery. The task never
  follows an Owner handoff or deletes a replacement Bot with the same name/ID.
  Existing final deletion checks still apply. Coordinate maintenance with the
  Owner: this is not a new global lock over already-running product requests.
- An accepted operation is durable, deduplicated and survives process restarts.
  One active retirement is permitted per tenant/environment/application, so a
  different target returns 409 while one is active. Repeated submissions of the
  same target join its operation without changing its original actor/reason.
  Revocation of the submitting administrator stops subsequent deliveries.

The task performs at most one lifecycle mutation per delivery, rechecks after
10 seconds (30 while waiting on approval), and expires after 24 hours. Exact Bot
publication reads have a SQL limit of 101 with no artifact hydration; histories
over 100 fail before any offline. No global Bot/container inventory scan,
provider health probe, new timer, table or index is introduced. Ordinary product
requests perform no new retirement reads or checks. Work uses the existing
bounded queue worker, not the request event loop; one retirement can still use
shared database/provider capacity, so this is not a zero-contention guarantee.

## Deployment and compatibility

The existing queue schema and `task_queue_worker.enabled=true` are required;
submission returns 503 without an enabled worker. Do not change queue concurrency
or existing authorization settings to enable this endpoint. Deploy the handler
to **all worker pods before the first submission**: older workers do not know the
new task type. Apply this rule on rollback too; finish or explicitly handle
active retirement tasks before removing handler support.

This is an additive Service API (`api.bot_retirement`) and two management routes.
Only the new administrator consumer uses the bounded publication read; existing
Bot, publication, collaborator and frontend interfaces are unchanged. No private
host code or submodule checkout is modified. The host must expose the management
route only through its existing authenticated backend access policy.
