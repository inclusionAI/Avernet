"""Domain errors owned by the bot-management context."""


class CreateBotForOthersError(Exception):
    """Stable create-for-others failure that the delivery adapter can serialize."""

    def __init__(self, message: str, *, error_code: int) -> None:
        super().__init__(message)
        self.error_code = error_code


class DefaultBotPassportRepairError(Exception):
    """Stable repair failure that the delivery adapter can serialize."""

    def __init__(self, message: str, *, error_code: int) -> None:
        super().__init__(message)
        self.error_code = error_code


class BotLookupAmbiguousError(RuntimeError):
    """A caller-specific Bot lookup matched more than one live row."""


class BotAddressNotFoundError(LookupError):
    """No live Bot matched the supplied stable or compatibility address."""


class BotAddressConflictError(ValueError):
    """Explicit stable and compatibility locators identify different Bots."""


class BotCreateError(Exception):
    """Base error for Bot creation policy failures."""


class BotCreationRetainedError(Exception):
    """Creation failed after its Bot row became the durable retry handle."""

    def __init__(self, *, bot_id: str, message: str) -> None:
        self.bot_id = bot_id
        super().__init__(message)


class BotTemplateInvalidError(BotCreateError):
    """The supplied Bot template attributes are malformed or unsupported."""


class BotCombinationUnsupportedError(BotCreateError):
    """The requested Bot/template combination cannot be created."""


class ApplicationCodingUnavailableError(BotCreateError):
    """Application Coding requires a Workspace Hosting capability."""


class IdentitySourceInvalidError(BotCreateError):
    """The declared identity Bot cannot supply identity to this Bot.

    Covers every rejection of ``identity_bot_id``: the target does not
    exist, is not visible to the caller, is soft-deleted, belongs to another
    entity, has no issued passport, has an empty agent code, or its declared
    scope does not contain this Bot's. The message names what is wrong.
    """


class DeviceRestartDeferred(Exception):
    """A guarded restart did not enter the existing device lifecycle."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
