"""Shared helpers for the agentswarm context.

``tx_retry`` lives here rather than in ``community.utils`` because nothing
outside this context uses it: the retry exists for the swarm tables, whose
concurrent writers collide under REPEATABLE READ the moment runs overlap.
Keeping it in-context makes the dependency visible in the boundary manifest
instead of hiding an agentswarm-specific concern in a shared namespace.
"""
