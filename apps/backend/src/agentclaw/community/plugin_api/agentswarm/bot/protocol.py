"""In-process seam for driving bot-kind personas through the host platform.

The subagent's job (provision a transient bot persona, drive it to READY,
chat one objective, delete it) is platform work this backend cannot do
itself — the binding lives host-side, not here: the community host
adapter (``plugins/community/agentswarm/host.py`` — the
create-with-manifest flow for provisioning, the grt_chat engine
transport for the chat leg) is bound by the ``AgentSwarmModule.bot_platform``
DI provider (``di/modules/agentswarm``) in the composition root's base
module list. Constructing the adapter requires no profile-level
identity of any kind — the provisioning owner is per-run and per-call
exclusively (the authenticated submitter the run carries; the platform
refuses a blank per-call ``owner_id`` rather than falling back), while
profiles whose platform-side dependencies that provider cannot resolve
keep the designed failure — bot-kind spawns fail
clear at the factory — and
the swarm defines the seam and the
composition root binds the host's in-process BotPlatform adapter; nothing
in agentswarm opens a socket, and a missing BotPlatform binding means
bot-kind spawns fail clear at the factory (the failure mode of the
removed HTTP implementation was hitting a 404 endpoint).

The seam carries a structured create request, not a platform document:
a BotCreateSpec (name, description, instructions, model, metadata) is the
product's create vocabulary (bot_name/bot_desc) in semantic form, and
translating it into the real create request — engine, cluster, bot_type
and space filled from the adapter's own deployment knowledge, the
five-category `bot_config_manifest` document (see docs/bot-config-manifest/)
composed and validated on the platform side — is the adapter's job.
"Adapters translate, core stays transport-agnostic": agentswarm never
sees or guesses the document format.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import NewType, Protocol, runtime_checkable

BotId = NewType("BotId", str)
#: The deployment tenant a leg acts under. A distinct type rather than a bare
#: ``str`` because only a transport that selects platform credentials per tenant
#: reads it — the vocabulary is the platform's, not this seam's, so an empty
#: default stays meaningful ("the caller did not scope this leg") and typing it
#: keeps the D18 boundary check honest about that.
TenantId = NewType("TenantId", str)
IdempotencyKey = NewType("IdempotencyKey", str)


@dataclass(frozen=True)
class BotCreateSpec:
    """Structured bot create request — what crosses the BotPlatform seam.

    The product creation vocabulary (bot_name/bot_desc) plus the
    per-agent provision parameters (engine/bot_type/identity_file)
    the catalog spec chose. The adapter derives cluster from engine
    (a bijection, not a config) and composes the manifest document.

    ``config_manifest``, when non-blank, is a complete five-category
    bot_config_manifest YAML document; the adapter submits it verbatim
    in place of the persona document it would otherwise synthesize
    (blank keeps that synthesis — additive default, no behavior
    change for existing callers).
    """
    name: str
    description: str = ""
    instructions: str = ""
    model: str | None = None
    engine: str = ""
    bot_type: str = "personal"
    identity_file: str = "SOUL.md"
    metadata: dict[str, str] = field(default_factory=dict)
    config_manifest: str = ""
    identity_bot_id: str | None = None
    """The Bot whose passport identity this one runs under.

    Set for bot-kind agents when the run named an identity source; ``None``
    means no source crossed this seam, so the platform provisions the Bot's
    own passport and it may wait for human approval.
    """






@runtime_checkable
class BotPlatform(Protocol):

    def create_bot(self, *, spec: BotCreateSpec,
                   idempotency_key: IdempotencyKey,
                   owner_id: str = "") -> BotId:
        """Provision a transient bot for the persona described by spec;
        returns a non-empty bot_id or raises when the platform cannot
        accept it. The adapter translates spec into the product create
        request and composes the manifest document. ``owner_id`` is the
        authenticated caller the bot is provisioned under."""
        ...

    def bot_status(self, bot_id: BotId, owner_id: str = "") -> str:
        """Current BotState-like status string for the bot, scoped to the
        provisioning owner."""
        ...

    def delete_bot(self, bot_id: BotId, owner_id: str = "") -> bool:
        """Best-effort removal of the transient bot."""
        ...

    def chat(self, bot_id: BotId, message: str, owner_id: str = "",
             session_key: str | None = None,
             cancel_event: threading.Event | None = None,
             timeout_seconds: float | None = None,
             tenant: TenantId = TenantId(""),
             continue_session: bool = False) -> str:
        """Send one objective and return the bot's raw reply text; the
        caller owns parsing. Non-2xx-equivalent failures raise. The wait
        is finite: a hung engine transport surfaces as a raised error
        (RuntimeError-family, e.g. the community adapter's ChatTimeoutError)
        rather than an unbounded block — the caller offloads this call to
        a thread, which must not be held hostage forever.

        ``session_key`` (async-run-and-resume D-I) names the engine-side
        conversation this turn belongs to. Callers SHOULD pass ``None``:
        each leg then starts a fresh conversation on the engine-served
        session (the platform resets it before the chat), so a re-executed
        turn — plain retry or post-crash respawn — never inherits the
        orphaned turn's history. An explicit key is only for a caller
        that owns a known-good engine session by name; novel keys are
        NOT auto-created by the engine (live-cluster evidence: a
        chat.send on an unknown key is refused ``accepted:false`` and
        then produces no events at all).

        ``cancel_event`` is the cooperative-cancel handle for the
        cancellable platform bridge (async-run-and-resume D-B): the
        caller sets it when the asyncio side is cancelled (slice lost,
        pool shutdown, run cancel) and a platform capable of honouring it
        unwinds its in-flight transport within its own receive bounds.
        A platform that does not support it ignores the event — its own
        deadline still bounds the wait.

        ``timeout_seconds`` is the caller's wait limit for this leg. Absent,
        the transport's deployment-configured default governs. The deadline is
        timed by the transport, never delegated to the engine or the platform.

        ``tenant`` names the deployment tenant this leg acts under. Only a
        transport that selects platform credentials per tenant reads it — the
        BaaS channel does, to choose the resource key row; the engine channel
        ignores it and behaves identically whether it is supplied or blank.
        Blank is allowed and falls back to the transport's configured default.

        ``continue_session`` asks the leg to carry on the conversation named by
        ``session_key`` instead of starting a fresh one. It is for a deliberate
        follow-up to the same Bot (an eval retry), never for a replay: a
        re-executed turn leaves it False so it cannot inherit the torn history
        the fresh default exists to prevent.
        """
        ...