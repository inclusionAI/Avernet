"""Deployment configuration for the economy/governance subsystem.

The configuration lives outside ``di/config.py`` because that shared module is
at the repository's 1,000-line file-size guard (R9). The matching providers
live in ``di/modules/economy_governance_module.py``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EconomyGovernanceConfig:
    """Economy/governance subsystem configuration (non-secret knobs only).

    Phase 1 enhancements:
      - expire_days      Days after creation before open notification expires.
      - notify_channel   Notification dispatch channel: ``"markdown"`` or
        ``"tc_card"``.  When ``"tc_card"`` but credentials are missing,
        auto-degrades to ``"markdown"`` (recorded in audit + notify_log).

    dry_run       True (default) → scan runs but does NOT create
                  GovernanceNotification rows; audit rows are written
                  with dry_run=1. Flip to False to enable real
                  notifications in pre/prod.
    skip_weekends  True (default) → skip DingTalk delivery on Saturday/Sunday.
                  The scan still runs (data readiness, state tracking), but
                  first delivery and reminders are suppressed until Monday.
    scan_hour     Daily scan hour (0-23). Default: 14 (after ODPS data).
    max_notify_per_run  Cap on new notifications per scan run.
    cooldown_days        Days after **any** closure (auto_resolved,
                  user_confirmed, mute_expired, no_response_expired)
                  before re-notifying the same bot.  Also used as the
                  grace period added to repair_deadline when the user
                  responds "need_time" (mute_until = repair_deadline +
                  cooldown_days).  One config, uniform everywhere.
    auto_silence_close_days     Consecutive normal days before auto-silence
                      closes a ticket (mute → closed).  Default: 7.
        auto_resolve_threshold_days  Consecutive normal days for auto-resolve.
    expire_days          Days until an unanswered open notification expires.
    notify_channel       Channel: ``"markdown"`` (sampleMarkdown batchSend)
                         or ``"tc_card"`` (createAndDeliver + Markdown reason
                         + detailLink).  TC card auto-degrades to markdown
                         when ``tc_card_template_id`` or ``app_key``/``app_secret``
                         are not configured.
    tc_card_id           Aix 卡片组件 ID (v3 React)。Neutral empty default —
                         corp env overlays supply the real component id via
                         YAML ``economy_governance.tc_card_id`` (OSS-0 #3).
                         Empty ⇒ tc_card auto-degrades to markdown.
    tc_card_template_id  DingTalk 卡片壳模板 ID（schema 后缀）。每个钉钉应用
                         需注册自己的模板；与 ``tc_card_id``（Aix React 组件 ID）
                         成对出现。来源：YAML ``economy_governance.tc_card_template_id``。
    """

    dry_run: bool = True
    skip_weekends: bool = True
    scan_hour: int = 14
    scan_minute: int = 0
    max_notify_per_run: int = 200
    cooldown_days: int = 14
    auto_silence_close_days: int = 7
    auto_resolve_threshold_days: int = 3
    expire_days: int = 7
    notify_channel: str = "tc_card"  # "tc_card" | "markdown"
    tc_card_id: str = ""
    tc_card_template_id: str = ""
    # TC card detail-link preview host. Neutral empty default — corp env overlays
    # supply the real endpoint via ``economy_governance.tc_card_preview_url``
    # (OSS-0 #3). Empty ⇒ the deep link carries no preview host (feature-off).
    tc_card_preview_url: str = ""
    # Backend card-callback URL for the TC-card React component's fetch POST.
    # Source: YAML ``economy_governance.iframe_callback_url`` — one canonical
    # value per deployment, supplied by the overlay SOFAPy merges.
    # Empty ⇒ the detailLink carries no callbackUrl (feedback form non-functional).
    iframe_callback_url: str = ""
