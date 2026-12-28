"""Unit tests for the extracted tracking-log analytics components."""

from io import BytesIO
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from source_analytics.config import AnalyticsSettings
from source_analytics.event_records import EventEnvelopeError, EventRecordService
from source_analytics.metrics import AnalyticsMetrics
from source_analytics.source_state import SourceStateStore
from source_analytics.tracking_log_service import TrackingLogAggregationService


class StateRedis:
    def __init__(self):
        self.states = {}
        self.values = {}
        self.locked_keys = set()
        self.hll = {}
        self.eval_results = []

    def set(self, key, value, nx=False, ex=None):
        if not nx:
            self.values[key] = value
            return True
        if key in self.locked_keys:
            return False
        self.locked_keys.add(key)
        self.states.setdefault(key, {})["token"] = value
        self.states[key]["ttl"] = ex
        return True

    def get(self, key):
        return self.values.get(key)

    def hset(self, key, mapping):
        self.states.setdefault(key, {}).update(mapping)

    def hincrby(self, key, field, increment):
        state = self.states.setdefault(key, {})
        state[field] = str(int(state.get(field, 0)) + increment)

    def hgetall(self, key):
        return self.states.get(key, {})

    def pfadd(self, key, *values):
        self.hll.setdefault(key, set()).update(values)
        return 1

    def pfcount(self, key):
        return len(self.hll.get(key, set()))

    def eval(self, script, _key_count, *args):
        if "EXPIRE" in script:
            return 1
        if "DEL" in script:
            self.locked_keys.discard(args[0])
            return 1
        checkpoint_key = args[1]
        if self.eval_results:
            result = self.eval_results.pop(0)
        else:
            result = 0 if checkpoint_key in self.values else 1
        if result:
            self.values[checkpoint_key] = args[2]
        return result

    def scan_iter(self, match):
        prefix = match.removesuffix("*")
        return (key for key in self.states if key.startswith(prefix))

    def exists(self, key):
        return int(key in self.locked_keys or key in self.values)


def test_event_service_streams_fallback_timestamps_from_object_partition():
    service = EventRecordService("customer360")
    records = service.iter_normalized_event_records(
        BytesIO(
            b'{"event_id":"11111111-1111-1111-1111-111111111111",'
            b'"payload":{"event_name":"page_view","user_id":"User-1"}}\n'
        ),
        "events/2026-09-18-12/events.jsonl",
        "source-1",
        "tenant-1",
    )

    event = next(records)

    assert event["event_time"] == "2026-09-18T12:00:00+00:00"
    assert event["event_name"] == "page_view"
    assert event["payload"]["user_id"] == "User-1"


def test_event_service_extracts_nested_profile_and_event_data_from_tracking_envelope():
    service = EventRecordService("customer360")
    event = service.normalize_event_record(
        {
            "schema_version": 1,
            "event_id": "11111111-1111-1111-1111-111111111111",
            "event_time": "2026-09-29T16:47:52.584Z",
            "event_name": "submit-contact",
            "identity": {
                "anonymous_id": "anonymous-1",
                "session_id": "session-1",
                "device_fingerprint": "fingerprint-1",
            },
            "payload": {
                "event_name": "submit-contact",
                "anonymous_id": "anonymous-1",
                "device_fingerprint": "fingerprint-1",
                "event_data": {
                    "form_id": "lottery-alert",
                    "email": "trieu@leocdp.com",
                },
                "profile_data": {
                    "user_id": "demo-subscriber",
                    "email": "trieu@leocdp.com",
                },
            },
        },
        "source-1",
        "tenant-1",
    )

    raw_profile = service.extract_raw_profile(event)

    assert event["email"] == "trieu@leocdp.com"
    assert event["anonymous_id"] == "anonymous-1"
    assert event["device_fingerprint"] == "fingerprint-1"
    assert raw_profile["email"] == "trieu@leocdp.com"
    assert raw_profile["anonymous_id"] == "anonymous-1"
    assert raw_profile["device_fingerprint"] == "fingerprint-1"


def test_event_service_normalizes_campaign_experiment_attribution():
    service = EventRecordService("customer360")
    event = service.normalize_event_record(
        {
            "event_id": "11111111-1111-1111-1111-111111111111",
            "event_time": "2026-09-30T12:00:00Z",
            "payload": {
                "event_name": "purchase",
                "campaign_id": "22222222-2222-2222-2222-222222222222",
                "experiment_variant_id": "33333333-3333-3333-3333-333333333333",
                "event_value": 125.5,
                "user_id": "user-1",
            },
        },
        "source-1",
        "tenant-1",
    )

    assert event["campaign_id"] == "22222222-2222-2222-2222-222222222222"
    assert event["experiment_variant_id"] == "33333333-3333-3333-3333-333333333333"
    assert service.extract_raw_profile(event)["event_payload"]["experiment_variant_id"] == event["experiment_variant_id"]


def test_validated_event_name_uses_catalog_names():
    catalog = frozenset({"page-view", "purchase"})
    expected = {
        "page_view": "page-view",
        "purchase": "purchase",
        "ui_click": None,
    }

    assert all(
        EventRecordService.validated_event_name({"event_name": name}, catalog) == result
        for name, result in expected.items()
    )


def test_event_service_rejects_unsupported_schema_version():
    service = EventRecordService("customer360")

    with pytest.raises(EventEnvelopeError, match="unsupported schema_version"):
        service.normalize_event_record(
            {
                "schema_version": 2,
                "event_id": "11111111-1111-1111-1111-111111111111",
                "event_time": "2026-09-18T12:00:00Z",
                "payload": {"event_name": "page_view"},
            },
            "source-1",
            "tenant-1",
        )


def test_event_service_rejects_records_without_a_valid_event_time():
    service = EventRecordService("customer360")

    with pytest.raises(EventEnvelopeError, match="event_time must be a valid"):
        service.normalize_event_record(
            {
                "event_id": "11111111-1111-1111-1111-111111111111",
                "payload": {"event_name": "page_view"},
            },
            "source-1",
            "tenant-1",
        )


def test_event_service_normalizes_legacy_non_uuid_event_id():
    service = EventRecordService("customer360")
    record = {
        "event_id": "event-1",
        "event_time": "2026-09-18T12:00:00Z",
        "payload": {"event_name": "page_view", "user_id": "User-1"},
    }

    first = service.normalize_event_record(record, "source-1", "tenant-1")
    second = service.normalize_event_record(record, "source-1", "tenant-1")

    assert UUID(first["event_id"])
    assert first["event_id"] == second["event_id"]
    assert first["event_id"] != "event-1"


def test_metrics_coerce_invalid_daily_values_and_worker_counters():
    assert AnalyticsMetrics.daily_stats({"2026-09-17": "12", "2026-09-18": "bad"}) == (
        2,
        12,
    )
    assert AnalyticsMetrics.aggregate_source_results(
        [
            {
                "skipped_running": None,
                "objects_processed": None,
                "events_added": "4",
            },
            {
                "skipped_running": True,
                "objects_processed": 1,
                "events_added": 2,
            },
        ]
    ) == {
        "sources_processed": 1,
        "sources_skipped_running": 1,
        "objects_processed": 1,
        "events_added": 6,
        "sources_total": 2,
    }


def test_source_state_store_tracks_lock_cursor_and_profiles():
    redis_client = StateRedis()
    settings = AnalyticsSettings.from_environment()
    state = SourceStateStore(redis_client, settings, lambda: "2026-09-18-12")

    token = state.acquire_source_lock("source-1", "run-1")
    assert token
    assert redis_client.hgetall(state.source_state_key("source-1"))["status"] == "running"

    state.save_source_cursor("source-1", "2026-09-18-12", "events/object.jsonl")
    state.add_profile_signatures("source-1", {"email:user@example.com"})
    assert state.get_source_cursor("source-1") == "events/object.jsonl"
    assert state.get_source_last_hour("source-1") == "2026-09-18-12"
    assert state.profile_count("source-1") == 1

    state.release_source_lock("source-1", token)
    assert state.get_source_statuses()[0]["status"] == "stale"


def test_source_state_accumulates_deduplicated_profile_analytics():
    redis_client = StateRedis()
    settings = AnalyticsSettings.from_environment()
    state = SourceStateStore(redis_client, settings, lambda: "2026-09-18-12")

    first = state.record_profile_event_analytics(
        "source-1",
        "raw-1",
        "event-1",
        event_name="page-view",
    )
    duplicate = state.record_profile_event_analytics(
        "source-1",
        "raw-1",
        "event-1",
        event_name="page-view",
    )
    second = state.record_profile_event_analytics(
        "source-1",
        "raw-1",
        "event-2",
        event_name="purchase",
    )

    assert first["total_tracked_events"] == 1
    assert duplicate == first
    assert second == {
        "page-view": 1,
        "purchase": 1,
        "total_tracked_events": 2,
    }


def test_tracking_service_uses_injected_source_loader():
    source_loader = MagicMock(return_value=[])
    connection = object()
    service = TrackingLogAggregationService(
        settings=AnalyticsSettings.from_environment(),
        s3_client=object(),
        redis_client=StateRedis(),
        db_connection=connection,
        source_loader=source_loader,
        database_connector=MagicMock(),
    )

    assert service.run(data_source_limit=7, lock_acquired=True) == {
        "sources_processed": 0,
        "sources_skipped_running": 0,
        "objects_processed": 0,
        "events_added": 0,
        "sources_total": 0,
    }
    source_loader.assert_called_once_with(connection, 7)


def test_tracking_service_rescans_active_receive_hour():
    settings = AnalyticsSettings.from_environment()
    service = TrackingLogAggregationService(
        settings=settings,
        s3_client=object(),
        redis_client=StateRedis(),
        db_connection=object(),
        source_loader=MagicMock(return_value=[]),
        database_connector=MagicMock(),
        clock=lambda: "2026-09-18-12",
    )
    service.state.save_source_cursor(
        "source-1",
        "2026-09-18-12",
        "events/2026-09-18-12/old-batch.jsonl.gz",
    )

    assert service._source_start_after("source-1") == "events/2026-09-18-11"


class ListingS3:
    """Fake S3 that honours Prefix and StartAfter like list_objects_v2."""

    def __init__(self, *keys):
        self.keys = set(keys)
        self.listed = []
        self.get_keys = []

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix="", StartAfter=""):
        self.listed = sorted(
            key for key in self.keys if key.startswith(Prefix) and key > StartAfter
        )
        return [{"Contents": [{"Key": key} for key in self.listed]}]

    def get_object(self, Bucket, Key):
        self.get_keys.append(Key)
        return {
            "Body": BytesIO(
                b'{"event_id":"11111111-1111-1111-1111-111111111111",'
                b'"payload":{"event_name":"page_view","user_id":"User-1"}}\n'
            )
        }


def build_service(s3, redis_client, current_hour="2026-09-18-12"):
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value.rowcount = 1
    repository = MagicMock()
    service = TrackingLogAggregationService(
        settings=AnalyticsSettings.from_environment(),
        s3_client=s3,
        redis_client=redis_client,
        db_connection=connection,
        source_loader=MagicMock(return_value=[("source-1", "tenant-1")]),
        database_connector=MagicMock(),
        dao_session_factory=lambda _tenant_id: MagicMock(),
        raw_profile_repository_factory=lambda _session: repository,
        clock=lambda: current_hour,
    )
    service.database.upsert_campaign_performance_event = MagicMock()
    return service, repository


def test_tracking_service_does_not_reprocess_a_checkpointed_file():
    s3 = ListingS3("events/2026-09-18-12/b.jsonl")
    redis_client = StateRedis()
    service, repository = build_service(s3, redis_client)
    service.run(data_source_limit=1, lock_acquired=True)
    s3.get_keys.clear()
    repository.reset_mock()
    service.database.upsert_campaign_performance_event.reset_mock()

    summary = service.run(data_source_limit=1, lock_acquired=True)

    assert s3.listed == ["events/2026-09-18-12/b.jsonl"]
    assert s3.get_keys == []
    repository.upsert_raw_profile.assert_not_called()
    service.database.upsert_campaign_performance_event.assert_not_called()
    assert summary["sources_processed"] == 1
    assert summary["objects_processed"] == 0
    assert summary["events_added"] == 0
    state = redis_client.hgetall(service.state.source_state_key("source-1"))
    assert state["status"] == "completed"
    assert state["total_tracked_event_cache"] == "1"


def test_tracking_service_picks_up_late_file_in_previous_hour():
    s3 = ListingS3("events/2026-09-18-11/m.jsonl")
    service, _repository = build_service(s3, StateRedis())
    service.run(data_source_limit=1, lock_acquired=True)
    s3.keys.add("events/2026-09-18-11/a.jsonl")
    s3.get_keys.clear()

    service.run(data_source_limit=1, lock_acquired=True)

    assert s3.get_keys == ["events/2026-09-18-11/a.jsonl"]


def test_tracking_service_active_hour_listing_excludes_older_days():
    s3 = ListingS3(
        "events/2026-09-16-12/old.jsonl",
        "events/2026-09-18-12/new.jsonl",
    )
    service, _repository = build_service(s3, StateRedis())
    service.state.save_source_cursor(
        "source-1", "2026-09-18-12", "events/2026-09-18-12/new.jsonl"
    )

    service.run(data_source_limit=1, lock_acquired=True)

    assert s3.listed == ["events/2026-09-18-12/new.jsonl"]


@pytest.mark.parametrize(
    "last_hour, expected",
    [
        ("2026-09-18-13", "events/2026-09-18-11"),
        ("2026-09-17-13", "events/2026-09-17-13"),
        ("2026-09-17-12", "events/cursor.jsonl"),
        ("2026-09-10-00", "events/cursor.jsonl"),
        ("not-an-hour", None),
    ],
)
def test_tracking_service_start_after_by_cursor_age(last_hour, expected):
    service, _repository = build_service(ListingS3(), StateRedis())
    service.state.save_source_cursor("source-1", last_hour, "events/cursor.jsonl")

    assert service._source_start_after("source-1") == expected


def test_tracking_service_retries_a_file_whose_processing_failed():
    s3 = ListingS3("events/2026-09-18-12/b.jsonl")
    redis_client = StateRedis()
    service, repository = build_service(s3, redis_client)
    repository.upsert_raw_profile.side_effect = RuntimeError("database down")

    with pytest.raises(RuntimeError, match="database down"):
        service.run(data_source_limit=1, lock_acquired=True)

    assert not service.state.is_processed(
        "data-tracking-source-1", "events/2026-09-18-12/b.jsonl"
    )
    repository.upsert_raw_profile.side_effect = None

    summary = service.run(data_source_limit=1, lock_acquired=True)

    assert summary["objects_processed"] == 1
