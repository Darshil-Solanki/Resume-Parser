"""Database-portable fields.

The project runs on SQLite by default and on PostgreSQL when ``DATABASE_URL`` points at one
(see ``docs/adr/0007-sqlite-default-postgres-optional.md``). ``ListField`` replaces Postgres
``ArrayField``: it stores a JSON list (``jsonb`` on Postgres, JSON text on SQLite) and offers a
portable ``__overlap`` lookup ("shares at least one element with").
"""

from typing import Any

from django.db import models
from django.db.models import Lookup


class ListField(models.JSONField):
    description = "A list of scalar values stored as JSON"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("default", list)
        kwargs.setdefault("blank", True)
        super().__init__(*args, **kwargs)


@ListField.register_lookup
class Overlap(Lookup):
    """``field__overlap=[a, b]``: the stored list contains at least one of the values.

    Postgres uses the jsonb ``?|`` operator (served by a GIN index); SQLite expands the list
    with ``json_each``. Values are compared as text.
    """

    lookup_name = "overlap"
    prepare_rhs = False

    def as_sql(self, compiler: Any, connection: Any) -> Any:
        lhs, lhs_params = self.process_lhs(compiler, connection)
        values = [str(v) for v in self.rhs]
        if not values:
            return "1 = 0", []
        marks = ", ".join(["%s"] * len(values))
        if connection.vendor == "postgresql":
            return f"{lhs} ?| ARRAY[{marks}]::text[]", [*lhs_params, *values]
        return (
            # lhs is a compiled column reference; values are bound parameters.
            f"EXISTS (SELECT 1 FROM json_each({lhs}) WHERE CAST(json_each.value AS TEXT)"  # noqa: S608  # nosec B608
            f" IN ({marks}))",
            [*lhs_params, *values],
        )
