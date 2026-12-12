# Failed publication reset implementation plan

**Goal:** Add one exact-entity/version failed-to-draft OpenAPI operation.
**Architecture:** Extend the existing lifecycle router and publication facade. Resolve the stable entity and source PK, authorize with the existing collaborator/lock seams, and reuse generic status/ext CAS.
**Tech Stack:** FastAPI, Pydantic, existing repositories and pytest.
**Spec:** [001-spec-output.md](001-spec-output.md)

1. Add failing facade tests for exact lookup, ext preservation, rejection and CAS race; observe missing-method failure.
2. Add the facade/protocol method, request DTO, thin HTTP endpoint and existing policy inventory rows.
3. Add real repository/HTTP tests, request/success/failure log assertions, and endpoint framework happy/error registrations.
4. Update owning lifecycle documentation and run affected tests plus HTTP architecture/inventory gates. Parent runs full Backend CI and handles the single-commit rebase/PR.
