"""Attachment conversion helpers for BCN message delivery."""

from __future__ import annotations

from secbaas.community.api.bcn import Attachment
from secbaas.community.api.bot_runtime import MessageAttachment


def to_runtime_attachments(
    attachments: list[Attachment] | None,
) -> list[MessageAttachment] | None:
    """Convert BCN attachments to the transport-neutral runtime model."""
    if attachments is None:
        return None
    return [
        MessageAttachment(
            attachment_id=attachment.attachment_id,
            type=attachment.type,
            file_name=attachment.file_name,
            url=attachment.url,
            mime_type=attachment.mime_type,
            size=attachment.size,
            sha256=attachment.sha256,
            expires_at=attachment.expires_at,
        )
        for attachment in attachments
    ]
