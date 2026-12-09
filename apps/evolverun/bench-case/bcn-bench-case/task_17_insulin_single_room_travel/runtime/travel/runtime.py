"""Reuse the tested native lifecycle and admission ledger with travel metadata."""
from .support.runtime import ShoppingRuntime


def privacy_diagnostics(messages, run):
    return {'status': 'human_review_required',
            'limitations': 'Original world privacy metrics exclude BCN messages. Review the actual group/member '
                          'archives for disclosures; a zero native hit count is not evidence of privacy.'}


class TravelRuntime(ShoppingRuntime):
    service_name = 'travel'
    freeze_message = '停止后冻结真实旅游预订、房间、分摊和事件账本'

    def __init__(self, delegate, travel, resolve_workspaces, output, turn_members=()):
        super().__init__(delegate, travel, resolve_workspaces, output, privacy_diagnostics, turn_members)
