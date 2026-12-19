"""Storage selection shared by legacy resource reads and deletion."""


def uses_remote_filesystem(provider: str | None, sandbox_id: str | None) -> bool:
    """Only Arca stores a sandbox ID. BaaS connects through the binding."""
    return provider == "baas" or (provider == "arca" and bool(sandbox_id))
