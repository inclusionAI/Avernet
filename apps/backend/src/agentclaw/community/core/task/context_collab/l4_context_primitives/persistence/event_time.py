"""Event DATETIME audit columns use Beijing wall time, independent of DB TZ."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import DateTime
from sqlalchemy.types import TypeDecorator

BEIJING = timezone(timedelta(hours=8), name="Asia/Shanghai")


def beijing_now() -> datetime:
    return datetime.now(BEIJING).replace(tzinfo=None)


class EventBeijingDateTime(TypeDecorator):
    """Normalize aware inputs on every ORM/Core bind; naive values are local time.

    Keep the physical DATETIME type. This applies only to Event GMT columns,
    never the domain occurrence timestamp or another business table's clock.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            return value.astimezone(BEIJING).replace(tzinfo=None)
        return value
