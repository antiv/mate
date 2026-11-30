"""
Search and sort for a list the API pages, as the dashboard's shared table asks for
them (static/js/data-table.js sends q, sort and dir; docs/dev/dashboard-components.md).

    query = search(query, q, [AuditLog.actor, AuditLog.action])
    query = ordered(query, sort, dir, {"timestamp": AuditLog.timestamp}, AuditLog.timestamp.desc())
"""

from typing import Any, Dict, Optional, Sequence

from sqlalchemy import or_

MAX_WORDS = 8


def search(query: Any, q: Optional[str], columns: Sequence[Any]) -> Any:
    """The rows holding every word of q, in any case, each in one of the columns. A word's
    % and _ are matched as themselves. At most MAX_WORDS words count."""
    for word in (q or "").split()[:MAX_WORDS]:
        query = query.filter(or_(*(column.icontains(word, autoescape=True) for column in columns)))
    return query


def ordered(query: Any, sort: Optional[str], direction: Optional[str], columns: Dict[str, Any],
            default: Any) -> Any:
    """Sorted by the column named sort, of those the list allows (columns), "asc" or
    "desc"; by default for anything else. Ties keep the default's order."""
    column = columns.get(sort or "")
    if column is None:
        return query.order_by(default)
    return query.order_by(column.desc() if direction == "desc" else column.asc(), default)
