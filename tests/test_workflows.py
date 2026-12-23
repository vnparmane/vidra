import json
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from earthwatch.config import Settings
from earthwatch.demo import scene_payload
from earthwatch.domain.models import SceneInput
from earthwatch.main import create_app
from earthwatch.domain.errors import Conflict
from earthwatch.providers.earth_search import EarthSearchProvider
from earthwatch.composition import Store


def add_series(client, site):
    for sequence in range(5):
        response = client.post('/api/scenes', json=scene_payload(site, sequence, size=8))
        assert response.status_code == 201
    return client.get('/api/events?event_type=built_up_signal').json()['events'][0]


def test_durable_queue_survives_restart_and_deduplicates(client, site):
    payload = scene_payload(site, 0, size=8)
    first = client.post('/api/scenes/queue', json=payload)
    assert first.status_code == 202
    task_id = first.json()['task_id']
    assert client.get('/api/health').json()['counts']['scenes'] == 0
    assert client.post('/api/scenes/queue', json=payload).json()['task_id'] == task_id
    reopened = Store(str(client.app.state.store.root))
    assert reopened.process_inbox()['outcomes'] == ['completed']
    assert len(reopened.scenes(site['site_id'])) == 1
    task = reopened.queue_repository.get(task_id)
    assert task['state'] == 'completed'
    assert 'payload' not in task and 'lease_token' not in task
    assert reopened.process_inbox()['processed'] == 0


def test_queue_transient_failure_retries_then_succeeds(client, site):
    store = client.app.state.store
    clock = [1000.0]
    store.queue_repository.clock = lambda: clock[0]
    task_id = client.post('/api/scenes/queue', json=scene_payload(site, 0, size=8)).json()['task_id']
    with patch.object(store.ingestion, 'ingest', side_effect=OSError('temporary disk problem')):
        assert store.queue.process()['outcomes'] == ['retry']
    assert store.queue_repository.get(task_id)['attempts'] == 1
    assert store.queue.process()['processed'] == 0
    clock[0] += 6
    assert store.queue.process()['outcomes'] == ['completed']
    assert store.queue_repository.get(task_id)['attempts'] == 2
    assert len(store.scenes(site['site_id'])) == 1


def test_queue_permanent_failure_and_explicit_retry(client, site):
    store = client.app.state.store
    original = scene_payload(site, 0, size=8)
    assert client.post('/api/scenes', json=original).status_code == 201
    conflicting = {**original, 'source': 'different source'}
    task_id = client.post('/api/scenes/queue', json=conflicting).json()['task_id']
    assert store.queue.process()['outcomes'] == ['failed']
    assert store.queue_repository.get(task_id)['attempts'] == 1
    assert client.post(f'/api/queue/{task_id}/retry').json()['state'] == 'queued'
    assert client.post(f'/api/queue/{task_id}/retry').status_code == 409
    assert store.queue.process()['outcomes'] == ['failed']
    assert client.post('/api/queue/missing/retry').status_code == 404
    assert client.get('/api/queue/missing').status_code == 404


def test_expired_leases_replay_safely_and_reject_stale_ack(client, site):
    store = client.app.state.store
    clock = [2000.0]
    store.queue_repository.clock = lambda: clock[0]
    payload = SceneInput.model_validate(scene_payload(site, 0, size=8))
    task_id = store.queue.enqueue(payload)['task_id']
    first = store.queue_repository.claim()
    assert store.queue_repository.claim() is None
    store.ingest(payload)
    clock[0] += store.settings.lease_seconds + 1
    second = store.queue_repository.claim()
    assert first['lease_token'] != second['lease_token']
    with pytest.raises(Conflict):
        store.queue_repository.finish(first, result={})
    result = store.ingest(payload)
    assert result['duplicate'] is True
    store.queue_repository.finish(second, result={'duplicate': True})
    assert store.queue_repository.get(task_id)['state'] == 'completed'
    assert len(store.scenes(site['site_id'])) == 1


def test_expired_leases_stop_at_maximum_attempts(client, site):
    store = client.app.state.store
    clock = [3000.0]
    store.queue_repository.clock = lambda: clock[0]
    task_id = store.queue.enqueue(SceneInput.model_validate(scene_payload(site, 0, size=8)))['task_id']
    for attempt in range(store.settings.max_attempts):
        assert store.queue_repository.claim()['attempts'] == attempt + 1
        clock[0] += store.settings.lease_seconds + 1
    assert store.queue_repository.claim() is None
    assert store.queue_repository.get(task_id)['state'] == 'failed'


def test_worker_processes_inbox_without_manual_endpoint(workspace):
    settings = Settings(data_dir=workspace, watch=True, poll_seconds=.05, allow_insecure_local_dev=True)
    with TestClient(create_app(settings=settings)) as client:
        site = client.post('/api/sites', json={'name': 'worker', 'bbox': [1, 1, 2, 2]}).json()
        temporary = Path(workspace) / 'inbox' / 'input.partial'
        temporary.write_text(json.dumps(scene_payload(site, 0, size=8)))
        temporary.replace(temporary.with_suffix('.json'))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if client.get('/api/health').json()['counts']['scenes']:
                break
            time.sleep(.03)
        else:
            pytest.fail('Background worker did not ingest the input')
        assert client.get('/api/health').json()['worker']['running'] is True
    assert client.app.state.worker.status()['running'] is False


def test_event_history_is_immutable_and_records_reviews(client, site):
    event = add_series(client, site)
    path = '/api/events/' + event['event_id']
    history = client.get(path + '/history').json()
    assert len(history) == 3
    first_version = history[-1]['version_id']
    snapshot = client.get(f'{path}/history/{first_version}').json()
    assert snapshot['status'] == 'review'
    assert len(snapshot['scenes']) == 3
    assert snapshot['confirming_dates'] == 1
    result = client.post(path + '/reviews', json={'reviewer': 'Analyst', 'note': 'Consistent time series',
                                                 'decision': 'accept', 'revision': event['revision']})
    assert result.status_code == 200
    assert len(client.get(path + '/history').json()) == 4
    assert client.get(f'{path}/history/{first_version}').json() == snapshot
    assert client.get(path + '/history/999999').status_code == 404


def test_reanalysis_is_idempotent_and_withdrawal_has_new_revision(client, site):
    event = add_series(client, site)
    path = '/api/events/' + event['event_id']
    history = client.get(path + '/history').json()
    assert client.post(f"/api/sites/{site['site_id']}/reanalyze").status_code == 200
    assert client.get(path + '/history').json() == history
    for month in (1, 2):
        payload = scene_payload(site, 2, size=8)
        payload.update(scene_id=f'late-{month}', acquired_at=f'2024-0{month}-01T00:00:00Z')
        assert client.post('/api/scenes', json=payload).status_code == 201
    current = client.get(path).json()
    assert current['status'] == 'withdrawn'
    assert current['revision'] != event['revision']
    assert client.get(path + '/history').json()[0]['status'] == 'withdrawn'


def test_temporal_queries_and_observation_candidates(client, site):
    add_series(client, site)
    root = f"/api/sites/{site['site_id']}"
    assert len(client.get(root + '/observations').json()) == 5
    assert len(client.get(root + '/candidates').json()) == 6
    assert client.get(root + '/timeline?operation=first').json()['scenes'][0]['scene_id'].endswith('-0')
    assert client.get(root + '/timeline?operation=latest').json()['scenes'][0]['scene_id'].endswith('-4')
    for operation, expected in [('before', 3), ('after', 2), ('nearest', 1), ('pair', 2)]:
        result = client.get(root + '/timeline', params={'operation': operation, 'timestamp': '2025-07-01T00:00:00Z'})
        assert len(result.json()['scenes']) == expected
    assert client.get(root + '/timeline?operation=nearest').status_code == 422
    assert client.get(root + '/timeline', params={'operation': 'between', 'timestamp': '2025-06-01T00:00:00Z', 'end': '2025-09-01T00:00:00Z'}).json()['scenes'][0]['scene_id'].endswith('-2')
    assert client.get(root + '/timeline', params={'operation': 'between', 'timestamp': '2025-06-01T00:00:00Z', 'end': '2025-01-01T00:00:00Z'}).status_code == 422


def test_provenance_graph_contains_only_evidence_references(client, site):
    event = add_series(client, site)
    graph = client.get('/api/events/' + event['event_id'] + '/graph').json()
    node_ids = {node['id'] for node in graph['nodes']}
    assert len(node_ids) == 7
    assert all(edge['source'] in node_ids and edge['target'] in node_ids for edge in graph['edges'])
    assert sum(edge['relation'] == 'supported_by' for edge in graph['edges']) == 3
    assert graph['revision'] == event['revision']


def test_alert_acknowledgment_is_idempotent(client, site):
    add_series(client, site)
    alert_id = client.get('/api/activity').json()['alerts'][0]['alert_id']
    first = client.post(f'/api/alerts/{alert_id}/acknowledge').json()
    assert first['actor'] == 'local-user'
    assert client.post(f'/api/alerts/{alert_id}/acknowledge').json() == first
    assert client.get('/api/activity').json()['alerts'][0]['acknowledged_by'] == 'local-user'
    assert client.post('/api/alerts/999999/acknowledge').status_code == 404


def test_evaluation_reports_real_counts_and_abstention(client):
    payload = {'dataset_id': 'test', 'partition': 'held-out-declared', 'synthetic': True,
               'labels': [True, True, False, False], 'predictions': {'pair': [True, False, True, False], 'temporal': [True, None, False, False]}}
    result = client.post('/api/evaluate', json=payload)
    assert result.status_code == 200
    methods = result.json()['methods']
    assert methods['pair']['precision'] == .5
    assert methods['pair']['recall'] == .5
    assert methods['pair']['iou'] == pytest.approx(1 / 3)
    assert methods['temporal']['coverage'] == .75
    assert methods['temporal']['abstained'] == 1
    assert methods['temporal']['precision'] == 1
    payload['predictions'] = {'unknown': [None] * 4}
    unknown = client.post('/api/evaluate', json=payload).json()['methods']['unknown']
    assert unknown['coverage'] == 0 and unknown['precision'] is None and unknown['recall'] is None
    payload['predictions'] = {'invalid': [True]}
    assert client.post('/api/evaluate', json=payload).status_code == 422


@pytest.mark.parametrize('catalog', [None, [], {}, {'features': None}, {'features': [{'id': 'bad', 'properties': []}]}])
def test_malformed_provider_responses_fail_cleanly(client, catalog):
    client.app.state.provider = EarthSearchProvider(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=catalog)))
    response = client.post('/api/discover', json={'name': 'discovery', 'bbox': [1, 1, 2, 2],
                                                'start': '2025-01-01T00:00:00Z', 'end': '2025-02-01T00:00:00Z'})
    assert response.status_code == 502


def test_provider_size_and_redirect_limits(client):
    provider = EarthSearchProvider(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b'12345')))
    provider.metadata_limit = 4
    client.app.state.provider = provider
    payload = {'name': 'discovery', 'bbox': [1, 1, 2, 2], 'start': '2025-01-01T00:00:00Z', 'end': '2025-02-01T00:00:00Z'}
    assert client.post('/api/discover', json=payload).status_code == 502
    client.app.state.provider = EarthSearchProvider(transport=httpx.MockTransport(lambda request: httpx.Response(302, headers={'location': 'http://internal.example'})))
    assert client.post('/api/discover', json=payload).status_code == 502


def test_public_host_and_origin_configuration(workspace, monkeypatch):
    monkeypatch.setenv('EARTHWATCH_API_KEYS', json.dumps([{'name': 'Admin', 'role': 'admin', 'token': 'a' * 40}]))
    monkeypatch.setenv('EARTHWATCH_ENABLE_DEMO', '1')
    monkeypatch.setenv('EARTHWATCH_ALLOWED_HOSTS', 'app.example.com')
    monkeypatch.setenv('EARTHWATCH_ALLOWED_ORIGINS', 'https://app.example.com')
    with TestClient(create_app(workspace, watch=False), base_url='https://app.example.com') as client:
        assert client.get('/api/health', headers={'Authorization': 'Bearer ' + 'a' * 40}).status_code == 200
        assert client.post('/api/demo', headers={'Authorization': 'Bearer ' + 'a' * 40, 'Origin': 'https://app.example.com'}).status_code == 200
        assert client.post('/api/demo', headers={'Authorization': 'Bearer ' + 'a' * 40, 'Origin': 'https://evil.example'}).status_code == 403
        assert client.get('/api/health', headers={'Authorization': 'Bearer ' + 'a' * 40, 'Host': 'evil.example'}).status_code == 400


def test_processor_manifest_works_outside_repo_root(tmp_path, monkeypatch):
    from earthwatch.services.analyst.processing import processor_manifest
    monkeypatch.chdir(tmp_path)
    manifest = processor_manifest()
    assert len(manifest['code_digest']) == 64


def test_absolute_data_dir_supported_for_operator_root(tmp_path):
    from earthwatch.common import relative_path
    absolute_root = str(tmp_path / 'mounted-data')
    settings = Settings(data_dir=absolute_root, watch=False, allow_insecure_local_dev=True)
    with TestClient(create_app(settings=settings)) as client:
        assert client.get('/api/health').status_code == 200
    with pytest.raises(ValueError):
        relative_path(absolute_root)


def test_worker_processes_queued_analysis_runs(workspace):
    from uuid import uuid4
    settings = Settings(data_dir=workspace, watch=True, poll_seconds=.05, allow_insecure_local_dev=True)
    with TestClient(create_app(settings=settings)) as client:
        site = client.post('/api/sites', json={'name': 'worker-analysis', 'bbox': [1, 1, 2, 2]}).json()
        scene = client.post('/api/scenes', json=scene_payload(site, 0, size=8)).json()['scene']
        inv = client.post('/api/analyst/investigations', json={
            'request_id': str(uuid4()),
            'title': 'Worker analysis',
            'notes': 'Automated worker test',
            'scene_ids': [scene['scene_id']],
        })
        assert inv.status_code == 201
        inv_data = inv.json()
        run = client.post(
            f"/api/analyst/investigations/{inv_data['investigation_id']}/analysis-runs",
            json={'investigation_revision': inv_data['revision']},
        )
        assert run.status_code == 202
        run_id = run.json()['run_id']
        deadline = time.monotonic() + 5
        state = None
        while time.monotonic() < deadline:
            state = client.get(f'/api/analyst/analysis-runs/{run_id}').json()['state']
            if state == 'complete':
                break
            time.sleep(0.05)
        assert state == 'complete'
        assert client.get('/api/health').json()['worker']['analysis_last_success'] is not None


def test_sentinel2_discovery_uses_earth_search_v1_assets():
    from earthwatch.production.ingest import discover_scenes
    stac_response = {
        'type': 'FeatureCollection',
        'features': [
            {
                'id': 'S2A_MISSING_SWIR',
                'bbox': [77.5, 12.9, 77.6, 13.0],
                'properties': {'datetime': '2024-02-01T05:00:00Z', 'eo:cloud_cover': 5.0},
                'assets': {
                    'red': {'href': 'https://example.com/red.tif'},
                    'green': {'href': 'https://example.com/green.tif'},
                    'nir': {'href': 'https://example.com/nir.tif'},
                    'scl': {'href': 'https://example.com/scl.tif'},
                },
            },
            {
                'id': 'S2A_VALID',
                'bbox': [77.5, 12.9, 77.6, 13.0],
                'properties': {'datetime': '2024-02-10T05:00:00Z', 'eo:cloud_cover': 3.0},
                'assets': {
                    'red': {'href': 'https://example.com/red.tif'},
                    'green': {'href': 'https://example.com/green.tif'},
                    'nir': {'href': 'https://example.com/nir.tif'},
                    'swir16': {'href': 'https://example.com/swir16.tif'},
                    'scl': {'href': 'https://example.com/scl.tif'},
                },
            },
        ],
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=stac_response))
    candidates = discover_scenes([77.5, 12.9, 77.6, 13.0], '2024-01-01T00:00:00Z', '2024-03-01T00:00:00Z', transport=transport)
    assert [c.scene_id for c in candidates] == ['S2A_VALID']
    assert set(candidates[0].assets) == {'red', 'green', 'nir', 'swir', 'scl'}


def test_value_error_http_mapping(client, site):
    invalid_kind = client.get('/api/analyst/analysis-runs/missing/artifacts/0?kind=invalid')
    assert invalid_kind.status_code == 422

    with patch.object(client.app.state.store.queue, 'enqueue', side_effect=ValueError("Serialized scene exceeds the queue's 4 MiB limit")):
        too_large = client.post('/api/scenes/queue', json=scene_payload(site, 0, size=8))
    assert too_large.status_code == 413

    with patch.object(client.app.state.store.analysis_runs, 'request', side_effect=ValueError('Analysis requires checksum-pinned input rasters')):
        unpinned = client.post('/api/analyst/investigations/inv-1/analysis-runs', json={'investigation_revision': 1})
    assert unpinned.status_code == 422


def test_queue_claim_and_finish_acquire_database_lock(client, site):
    store = client.app.state.store
    payload = SceneInput.model_validate(scene_payload(site, 0, size=8))
    store.queue.enqueue(payload)
    events = []

    class TrackingLock:
        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            events.append('enter')
            return self.inner.__enter__()

        def __exit__(self, *args):
            events.append('exit')
            return self.inner.__exit__(*args)

    store.database.lock = TrackingLock(store.database.lock)
    task = store.queue_repository.claim()
    assert task is not None
    assert events == ['enter', 'exit']
    events.clear()
    store.queue_repository.finish(task, result={'ok': True})
    assert events == ['enter', 'exit']


def test_temporal_selection_sorts_by_parsed_datetime():
    from earthwatch.services.timeline import temporal_selection

    scenes = [
        {'scene_id': 'later-utc', 'acquired_at': '2025-01-10T10:00:00+00:00'},
        {'scene_id': 'earlier-offset', 'acquired_at': '2025-01-10T10:00:01+02:00'},
    ]
    ordered = temporal_selection(scenes, 'all')
    assert [scene['scene_id'] for scene in ordered] == ['earlier-offset', 'later-utc']


def test_resource_budget_accepts_absolute_path(tmp_path):
    from earthwatch.production.operations import ResourceBudget

    budget = ResourceBudget(tmp_path / 'control', daily_units=100, clock=lambda: 120.0)
    assert budget.reserve('local', 'op1', 25)['remaining'] == 75


def test_research_compare_parses_timestamps(client, site):
    store = client.app.state.store
    with patch.object(store.catalog, 'scene', side_effect=[
        {'scene_id': 'b', 'site_id': site['site_id'], 'acquired_at': '2025-01-10T10:00:00+00:00', 'synthetic': True},
        {'scene_id': 'a', 'site_id': site['site_id'], 'acquired_at': '2025-01-10T10:00:01+02:00', 'synthetic': True},
    ]), patch('earthwatch.api.routes.research.ModelRegistry.load', return_value={'synthetic': True}):
        response = client.post('/api/research/models/m1/compare', json={'before_scene': 'b', 'after_scene': 'a'})
    assert response.status_code == 422