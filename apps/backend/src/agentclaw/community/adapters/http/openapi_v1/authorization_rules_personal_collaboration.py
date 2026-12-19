"""Additional lock bars for ordinary personal Bots in Team Spaces only.

These operations keep their existing role/ownership checks. They previously
needed no Bot lock for personal Bots; coding, desktop, private-space personal
and service Bots retain that policy. Membership/approval and conversation
operations are deliberately absent so collaboration can be granted without a lock.
"""

_BASE = "/openapi/v1/bots/{bot_id}"
TEAM_PERSONAL_EDIT_LOCK_OPERATIONS = frozenset({
    ("PUT", _BASE),
    ("PUT", f"{_BASE}/engine/config"),
    ("POST", f"{_BASE}/engine/restart"),
    ("PUT", f"{_BASE}/approvals/mode"),
    ("PUT", f"{_BASE}/skill-sets/{{set_id}}"),
    ("POST", f"{_BASE}/render-screens"),
    ("PATCH", f"{_BASE}/render-screens/{{render_screen_id}}"),
    ("DELETE", f"{_BASE}/render-screens/{{render_screen_id}}"),
})
