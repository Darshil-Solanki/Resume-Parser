"""Database triggers that make ``compliance_auditevent`` append-only (UPDATE/DELETE, and on
Postgres TRUNCATE, are rejected). Used by migration 0002 and by the tamper-detection test."""

from typing import Any

POSTGRES_FORWARD = """
CREATE OR REPLACE FUNCTION compliance_audit_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'compliance_auditevent is append-only (% blocked)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER compliance_auditevent_no_update_delete
    BEFORE UPDATE OR DELETE ON compliance_auditevent
    FOR EACH ROW EXECUTE FUNCTION compliance_audit_append_only();

CREATE TRIGGER compliance_auditevent_no_truncate
    BEFORE TRUNCATE ON compliance_auditevent
    FOR EACH STATEMENT EXECUTE FUNCTION compliance_audit_append_only();
"""
POSTGRES_REVERSE = """
DROP TRIGGER IF EXISTS compliance_auditevent_no_truncate ON compliance_auditevent;
DROP TRIGGER IF EXISTS compliance_auditevent_no_update_delete ON compliance_auditevent;
DROP FUNCTION IF EXISTS compliance_audit_append_only();
"""
SQLITE_FORWARD = [
    "CREATE TRIGGER IF NOT EXISTS compliance_auditevent_no_update BEFORE UPDATE"
    " ON compliance_auditevent BEGIN"
    " SELECT RAISE(ABORT, 'compliance_auditevent is append-only (UPDATE blocked)'); END",
    "CREATE TRIGGER IF NOT EXISTS compliance_auditevent_no_delete BEFORE DELETE"
    " ON compliance_auditevent BEGIN"
    " SELECT RAISE(ABORT, 'compliance_auditevent is append-only (DELETE blocked)'); END",
]
SQLITE_REVERSE = [
    "DROP TRIGGER IF EXISTS compliance_auditevent_no_update",
    "DROP TRIGGER IF EXISTS compliance_auditevent_no_delete",
]


def install(schema_editor: Any, *, reverse: bool = False) -> None:
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        schema_editor.execute(POSTGRES_REVERSE if reverse else POSTGRES_FORWARD, params=None)
    elif vendor == "sqlite":
        for sql in SQLITE_REVERSE if reverse else SQLITE_FORWARD:
            schema_editor.execute(sql, params=None)
