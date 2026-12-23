"""Classification-batch reads for the Bot repository.

Sibling of :mod:`stage_catalog` under the R9 file-size split: the bounded
batch member-address lookup lives here as free functions, and
``BotRepository`` delegates with its own ``Model``/env filters so the class
keeps exactly the class-level query semantics (tenant guard included).
"""

from typing import Any, Dict, List, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session


def classification_address_rows(
    session: Session, model, env_filter, pairs: List[tuple[str, Optional[str]]],
) -> List[Dict[str, Any]]:
    """Live Bots for classification-batch member addresses, with stages.

    Each pair is ``(bot_id, entity_id|None)`` and mirrors the single
    classification lookups exactly: with an entity id it is an exact
    ``ac_bots`` row (``get_by_id_and_entity``); without one the bot id
    must be unique among live rows in this env (``get_unique_by_id``'s
    fail-closed rule — an ambiguous id contributes nothing here rather
    than raising, because a batch's misses are silent). The ambiguity
    count consults every live row of the bot id, never just the ones
    this request also names by entity, so a bot id that is addressable
    by entity in this same request still returns nothing for its bare
    form.

    Results follow the request's de-duplicated pair order, one item per
    hit pair; ``entity_id`` echoes only when the pair carried it. The
    stage is the classification three-way value (``online`` >
    ``verify`` > ``draft``), resolved in the same session and only for
    the ``service`` rows on the page. Nothing beyond the classification
    allowlist is returned, and no publish id, version or binding leaves
    this function.
    """
    ordered_pairs = list(dict.fromkeys(pairs))
    entity_pairs = [(bot_id, entity_id) for bot_id, entity_id in ordered_pairs if entity_id]
    bare_ids = [
        bot_id for bot_id, entity_id in ordered_pairs if not entity_id
    ]
    if not entity_pairs and not bare_ids:
        return []
    from .stage_catalog import resolve_classification_stages

    entity_rows = {}
    bare_rows = {}
    if entity_pairs:
        # COSEC: SQLAlchemy binds both identifiers; never interpolate
        # request values into a raw SQL expression.
        for row in session.query(model).filter(
            or_(*[and_(model.bot_id == bot_id, model.entity_id == entity_id)
                  for bot_id, entity_id in entity_pairs]),
            model.is_delete == 0, env_filter,
        ).all():
            entity_rows[(row.bot_id, row.entity_id)] = row
    if bare_ids:
        counts = dict(session.query(
            model.bot_id, func.count(model.id),
        ).filter(
            model.bot_id.in_(bare_ids),
            model.is_delete == 0, env_filter,
        ).group_by(model.bot_id).all())
        unique_ids = [bot_id for bot_id, count in counts.items() if count == 1]
        if unique_ids:
            # COSEC: SQLAlchemy binds the identifier; never interpolate a
            # request value into a raw SQL expression.
            for row in session.query(model).filter(
                model.bot_id.in_(unique_ids),
                model.is_delete == 0, env_filter,
            ).all():
                bare_rows[row.bot_id] = row

    resolved = [
        (bot_id, entity_id, entity_rows.get((bot_id, entity_id))
         if entity_id else bare_rows.get(bot_id))
        for bot_id, entity_id in ordered_pairs
    ]
    rows = [row for _, _, row in resolved if row is not None]
    service_rows = [row for row in rows if row.bot_type == "service"]
    stages = resolve_classification_stages(
        session, [row.id for row in service_rows],
    ) if service_rows else {}
    return [{
        "bot_id": bot_id,
        "entity_id": entity_id,
        "bot_type": row.bot_type or "personal",
        "stage": stages.get(row.id, "draft") if row.bot_type == "service" else None,
    } for bot_id, entity_id, row in resolved if row is not None]


def stages_by_pks(session: Session, bot_pks: List[int]) -> Dict[int, str]:
    """The classification stage of each Bot primary key, or nothing for absent ones.

    Single-bot classification uses this to stay on the same resolver as
    the batch endpoint. Pks are filtered to service Bots downstream of the
    caller's allowlist decisions; this function resolves what it is given.
    """
    if not bot_pks:
        return {}
    from .stage_catalog import resolve_classification_stages

    return resolve_classification_stages(session, bot_pks)
