"""P2P observation boundaries never change the native BCS session."""
from .transcript import timestamp_key


def freeze(messages, sid, cutoff_ms):
    rows = []
    for row in messages:
        if not isinstance(row, dict) or row.get('session_id', sid) != sid or not sid:
            raise ValueError('Mismatched peer Session')
        stamp = timestamp_key(row)
        if not stamp > 0:
            raise ValueError('Missing peer evidence timestamp')
        if stamp <= cutoff_ms / 1000:
            rows.append(row)
    return sorted(rows, key=timestamp_key)


def peer_delivery(rows, run):
    """Use only the entry member's last public answer, never a tool result or a peer's answer."""
    sender = run['members'][run['entry_member']]
    for row in reversed(rows):
        text = row.get('content')
        if (row.get('sender') == sender and row.get('role') == 'assistant'
                and isinstance(text, str) and text.strip() not in ('', 'NO_REPLY')):
            return dict(sender=sender, timestamp=row['timestamp'], text=text.strip())
    return None


def peer_timing(delivery, started_ms, cutoff_ms):
    """Measure the candidate reply from dispatch, independently of grading and idle wait."""
    elapsed = None
    if delivery:
        stamp = round(timestamp_key(delivery) * 1000)
        if started_ms <= stamp <= cutoff_ms:
            elapsed = (stamp - started_ms) / 1000
    return dict(delivery_seconds=elapsed, observation_seconds=(cutoff_ms - started_ms) / 1000)
