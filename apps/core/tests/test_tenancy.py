import pytest
from django.db import connection

from apps.core.models import UnscopedTenantQueryError
from tests.tenancy.models import Widget

pytestmark = pytest.mark.django_db


@pytest.fixture
def widgets(org, other_org):
    Widget.all_objects.create(org=org, name="mine")
    Widget.all_objects.create(org=other_org, name="theirs")


@pytest.mark.parametrize(
    "op",
    [
        lambda qs: list(qs),
        lambda qs: qs.count(),
        lambda qs: qs.exists(),
        lambda qs: qs.first(),
        lambda qs: qs.get(name="mine"),
        lambda qs: qs.update(name="x"),
        lambda qs: qs.delete(),
        lambda qs: list(qs.iterator()),
    ],
)
def test_unscoped_queries_raise(widgets, op):
    with pytest.raises(UnscopedTenantQueryError):
        op(Widget.objects.filter(name__isnull=False))


def test_for_org_returns_only_that_orgs_rows(widgets, org):
    assert [w.name for w in Widget.objects.for_org(org)] == ["mine"]
    assert Widget.objects.for_org(org).filter(name="theirs").count() == 0


def test_scope_survives_chaining(widgets, org):
    qs = Widget.objects.for_org(org).filter(name__startswith="m").order_by("name").exclude(pk=None)
    assert qs.count() == 1


def test_for_org_none_is_rejected():
    with pytest.raises(UnscopedTenantQueryError):
        Widget.objects.for_org(None)


def test_explicit_unscoped_opt_out(widgets):
    assert Widget.objects.unscoped().count() == 2


def test_default_manager_is_plain_for_admin_and_relations(widgets):
    assert Widget._default_manager.count() == 2


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Row-Level Security is Postgres-only")
def test_postgres_rls_blocks_deliberately_unscoped_query(org, other_org):
    from django.db import connection
    from django.utils import timezone

    from apps.candidates.models import Candidate
    from apps.core.rls import set_org

    now = timezone.now()
    for o in (org, other_org):
        Candidate.all_objects.create(
            org=o, legal_basis="consent", retention_until=now, last_activity_at=now
        )
    with connection.cursor() as cur:
        # Superusers bypass RLS; production connects as a non-superuser owner (see
        # docs/readme.md, "Using PostgreSQL"). Emulate that role inside the test transaction.
        cur.execute("CREATE ROLE ri_rls_probe NOLOGIN NOSUPERUSER NOBYPASSRLS")
        cur.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO ri_rls_probe")
        cur.execute("SET LOCAL ROLE ri_rls_probe")
    try:
        set_org(org.pk)
        with connection.cursor() as cur:  # raw SQL, no tenant filter at all
            cur.execute("SELECT org_id FROM candidates_candidate")
            rows = {r[0] for r in cur.fetchall()}
        assert rows == {org.pk}
        assert Candidate.all_objects.count() == 1  # ORM bypass of TenantManager is also blocked
    finally:
        set_org(None)
    assert Candidate.all_objects.count() == 2  # system context (background jobs)
    with connection.cursor() as cur:
        cur.execute("RESET ROLE")
