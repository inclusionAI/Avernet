# Task Escort: management writes

TeamClaw uses the existing same-origin HarnessFlow gateway. Mutating requests carry `X-Workflow-Management-CSRF: 1`, an explicit `X-User-Id` matching the verified gateway principal, and `Content-Type: application/json` (DELETE can omit the body). The host also validates `Origin` and requires workflow edit access. Management writes must not include `user_id` in the URL query. The browser never retries a mutation automatically; it refreshes after a version conflict. After workflow creation, both the permission PUT and its GET readback use the original requester’s `X-User-Id`, with no `user_id` query on either request. If either step fails, retry the grant for the existing workflow; do not create another workflow.

The paths below are relative to `/openapi/v1/harnessflow/api`.

| Operation | Contract |
| --- | --- |
| Bot permission add/update | `PUT /workflows/{id}/bot-permissions`: `botOwnerId`, nullable `botId`, numeric `canView`, `canExecute`, `canEdit` (`0` or `1`). |
| Bot permission removal | `DELETE /workflows/{id}/bot-permissions`: `permissionId`, `botOwnerId`, `botId` (empty for owner-level grants) must refer to the same grant. |
| Facade commands | `POST /facades` is create-only. `PUT /facades/{command}` edits the remark only. `DELETE /facades/{command}` requires `workflowId` in the query. POST/PUT take explicit `workflowId` in JSON. |
| Automation | `PUT /task-guard/workflows/{id}/auto-analysis` compares the policy version; a recipient update additionally compares the notification version. `POST /task-guard/workflows/{id}/automation-retry` accepts one eligible `jobId`. |
| DingTalk configuration | `GET /workflows/{id}/notification-config?projection=management` returns `hasSecret`, not secret material. `PUT` omits `appSecret` to keep the stored secret; `DELETE` removes the config. |
| HTTP callback configuration | `GET /workflows/{id}/callback-configs?projection=management` returns secret presence and destination origin only. `DELETE /workflows/{id}/callback-configs/{configId}` is workflow-scoped. TeamClaw blocks create/edit pending runtime destination and payload controls. |
| Restore historical definition | `GET /workflows/{id}/history/by-deploy/{number}/restore` returns an opaque `draftToken`, workflow ID and exact deployment number. `POST` to the same path supplies `{expectedDraftToken}`. It requires a single active deployment and updates only the saved draft. It neither inserts a runnable history entry, publishes, switches the active deployment, nor restores scripts. |
| Delete workflow | `DELETE /workflows/{id}` deletes a database-only workflow with no Pack or deploy history. It transactionally removes its definition, grants, command bindings, notification and callback configs, and preserves run history. Pack-backed or previously deployed workflows return `WORKFLOW_RETIREMENT_REQUIRED`; this endpoint is not a runtime retirement mechanism. |

Secret projections and token reads require the matching verified actor and edit access. Keep the actual secret and callback URL out of browser state. No panel sends a test callback or DingTalk message.
