import json
from types import SimpleNamespace

import pytest

from earthwatch.domain.errors import Conflict
from earthwatch.production.analyst_catalog import PostgisAnalystRepository
from earthwatch.production.outbox import CONSUMER, CatalogOutbox
from tests.test_catalog_production import ScriptedConnection, source


class WorkflowConnection(ScriptedConnection):
    def __init__(self, steps, *, fence_success=True):
        super().__init__(steps)
        self.fence_success = fence_success

    def execute(self, sql, parameters=()):
        rows = super().execute(sql, parameters)
        rows.rowcount = 0 if "SET state='complete'" in sql and not self.fence_success else 1
        return rows


def consumer(connection):
    return CatalogOutbox(PostgisAnalystRepository(SimpleNamespace(connect=lambda: connection), "alpha"))


def test_outbox_claim_uses_membership_not_unsafe_timestamp_cursor():
    connection = WorkflowConnection([
        ("INSERT INTO ew_catalog_deliveries", []), ("SET state='failed'", []),
        ("SELECT record_id", [{"record_id": "late-commit"}]), ("SET state='running'", []),
    ])
    claim = consumer(connection).claim()
    assert claim["record_id"] == "late-commit" and claim["lease_token"]
    sql = next(sql for sql, values in connection.calls if "INSERT INTO ew_catalog_deliveries" in sql)
    assert "NOT EXISTS" in sql and "ON CONFLICT DO NOTHING" in sql
    assert connection.committed


@pytest.mark.parametrize("fence_success", [True, False])
def test_outbox_projects_current_revision_and_fences_effects(fence_success):
    current = {"investigation_id": "case", "revision": 7, "scenes": [{"scene_id": "new-evidence"}]}
    connection = WorkflowConnection([
        ("SELECT attempts", [{"attempts": 1}]),
        ("SELECT event_type", [{"event_type": "investigation_revision", "aggregate_id": "case"}]),
        ("SELECT document FROM ew_catalog_investigations", [{"document": current}]),
        ("INSERT INTO ew_catalog_investigation_views", []), ("SET state='complete'", []),
    ], fence_success=fence_success)
    claim = {"record_id": "old-revision-event", "lease_token": "owned"}
    if fence_success:
        assert consumer(connection).process(claim)["revision"] == 7
        assert connection.committed
    else:
        with pytest.raises(Conflict):
            consumer(connection).process(claim)
        assert connection.rolled_back
    call = next(values for sql, values in connection.calls if "INSERT INTO ew_catalog_investigation_views" in sql)
    assert call[:2] == ("alpha", CONSUMER) and json.loads(call[-1])["revision"] == 7


def test_expired_outbox_worker_cannot_touch_projections():
    connection = WorkflowConnection([("SELECT attempts", [])])
    with pytest.raises(Conflict):
        consumer(connection).process({"record_id": "record", "lease_token": "expired"})
    assert not any("INSERT INTO ew_catalog_series" in sql for sql, values in connection.calls)


def test_observation_projection_groups_authoritative_metadata(source):
    store, scene = source
    connection = WorkflowConnection([
        ("SELECT attempts", [{"attempts": 1}]),
        ("SELECT event_type", [{"event_type": "observation_published", "aggregate_id": scene["scene_id"]}]),
        ("SELECT document FROM ew_catalog_observations", [{"document": scene}]),
        ("SELECT document FROM ew_catalog_observations", [{"document": scene}]),
        ("INSERT INTO ew_catalog_series", []), ("SET state='complete'", []),
    ])
    assert consumer(connection).process({"record_id": "record", "lease_token": "owned"})["series_count"] == 1
    document = next(values[-1] for sql, values in connection.calls if "INSERT INTO ew_catalog_series" in sql)
    assert json.loads(document)["observations"][0]["input_digest"] == scene["digest"]


def test_outbox_retry_backoff_records_error_type_only():
    connection = WorkflowConnection([("SELECT attempts", [{"attempts": 3}]), ("SET state=%s", [])])
    consumer(connection).fail({"record_id": "record", "lease_token": "owned"}, RuntimeError("secret endpoint"))
    values = connection.calls[-1][1]
    assert values[:3] == ("failed", "RuntimeError", 8)
    assert "secret endpoint" not in str(connection.calls)