import pytest
from fastapi.testclient import TestClient

from vidra.config import Principal, Settings
from vidra.main import create_app


TOKENS = {role: role.ljust(40, '_') for role in ('viewer', 'analyst', 'admin')}


@pytest.fixture
def protected(workspace):
    settings = Settings(data_dir=workspace, watch=False, enable_demo_routes=True,
                        principals=tuple(Principal(name=role.title(), role=role, token=token) for role, token in TOKENS.items()))
    with TestClient(create_app(settings=settings)) as client:
        yield client


def headers(role):
    return {'Authorization': 'Bearer ' + TOKENS[role]}


def test_public_capabilities_and_protected_data(protected):
    capabilities = protected.get('/api/capabilities').json()
    assert capabilities['auth_required'] is True
    assert 'remoteclip-embeddings' in capabilities['implemented']
    assert 'qdrant-vector-search' in capabilities['implemented']
    assert 'multi-sensor-cog-ingestion' in capabilities['implemented']
    assert protected.get('/').status_code == 200
    assert protected.get('/static/api.js').status_code == 200
    for path in ['/api/health', '/api/sites', '/api/events', '/api/queue', '/api/activity']:
        assert protected.get(path).status_code == 401
        assert protected.get(path, headers=headers('viewer')).status_code == 200
    assert protected.get('/api/integrity').status_code == 401
    assert protected.get('/api/integrity', headers=headers('viewer')).status_code == 403
    assert protected.get('/api/integrity', headers=headers('analyst')).status_code == 403
    assert protected.get('/api/integrity', headers=headers('admin')).status_code == 200
    response = protected.get('/api/health', headers=headers('viewer'))
    assert response.json()['actor'] == 'Viewer'
    assert response.headers['cache-control'] == 'no-store'
    assert not any(token in response.text for token in TOKENS.values())


def test_reader_cannot_ingest_review_or_run_workers(protected):
    for role in ('viewer', 'analyst'):
        for path in ['/api/demo', '/api/inbox/process', '/api/sites', '/api/scenes', '/api/scenes/queue', '/api/queue/example/retry']:
            assert protected.post(path, json={}, headers=headers(role)).status_code == 403
    assert protected.post('/api/events/example/reviews', json={}, headers=headers('viewer')).status_code == 403
    assert protected.post('/api/alerts/1/acknowledge', headers=headers('viewer')).status_code == 403


def test_named_actor_cannot_be_spoofed_in_review(protected):
    assert protected.post('/api/demo', headers=headers('admin')).status_code == 200
    event = protected.get('/api/events', headers=headers('viewer')).json()['events'][0]
    response = protected.post(f"/api/events/{event['event_id']}/reviews", json={
        'decision': 'accept', 'reviewer': 'Spoofed identity', 'note': 'Evidence reviewed', 'revision': event['revision']}, headers=headers('analyst'))
    assert response.status_code == 200
    assert response.json()['review']['reviewer'] == 'Analyst'
    alert_id = protected.get('/api/activity', headers=headers('viewer')).json()['alerts'][0]['alert_id']
    assert protected.post(f'/api/alerts/{alert_id}/acknowledge', headers=headers('analyst')).json()['actor'] == 'Analyst'


@pytest.mark.parametrize('authorization', ['', 'Basic bad', 'Bearer bad', 'Bearer ' + 'x' * 40])
def test_invalid_tokens_fail_closed(protected, authorization):
    assert protected.get('/api/health', headers={'Authorization': authorization}).status_code == 401


def test_credentials_do_not_bypass_origin_guard(protected):
    request_headers = {**headers('admin'), 'Origin': 'https://other.example'}
    assert protected.post('/api/demo', headers=request_headers).status_code == 403
    assert protected.get('/api/health?token=' + TOKENS['admin']).status_code == 401


@pytest.mark.parametrize('arguments', [
    {'name': 'user', 'role': 'owner', 'token': 'x' * 40},
    {'name': 'user', 'role': 'admin', 'token': 'short'},
    {'name': ' ', 'role': 'admin', 'token': 'x' * 40},
])
def test_invalid_principal_configuration_is_rejected(arguments):
    with pytest.raises(ValueError):
        Principal(**arguments)


def test_invalid_configuration_fails_at_startup(workspace, monkeypatch):
    with pytest.raises(ValueError):
        Settings(data_dir=workspace, poll_seconds=0)
    with pytest.raises(ValueError):
        Settings(data_dir='../outside')
    with pytest.raises(ValueError):
        Settings(data_dir=workspace, principals=(Principal('first', 'viewer', 'x' * 40), Principal('second', 'admin', 'x' * 40)))
    monkeypatch.setenv('VIDRA_API_KEYS', '{"invalid":true}')
    with pytest.raises(ValueError):
        Settings.from_env(data_dir=workspace)


def test_openapi_describes_auth_without_exposing_tokens(protected):
    schema = protected.get('/openapi.json').json()
    assert schema['components']['securitySchemes']['NamedToken']['scheme'] == 'bearer'
    assert schema['paths']['/api/events']['get']['security'] == [{'NamedToken': []}]
    assert not any(token in str(schema) for token in TOKENS.values())


def test_unauthenticated_startup_requires_explicit_loopback_dev_flag(workspace, monkeypatch):
    monkeypatch.delenv('VIDRA_API_KEYS', raising=False)
    monkeypatch.delenv('VIDRA_ALLOW_INSECURE_DEV', raising=False)
    monkeypatch.delenv('VIDRA_HOST', raising=False)
    with pytest.raises(ValueError, match='Authentication is required'):
        create_app(workspace, watch=False)

    with pytest.raises(ValueError, match='loopback bind address'):
        Settings(data_dir=workspace, allow_insecure_local_dev=True, bind_host='0.0.0.0')

    monkeypatch.setenv('VIDRA_ALLOW_INSECURE_DEV', '1')
    monkeypatch.setenv('VIDRA_HOST', '0.0.0.0')
    with pytest.raises(ValueError, match='loopback bind address'):
        Settings.from_env(data_dir=workspace, watch=False)

    monkeypatch.setenv('VIDRA_HOST', '127.0.0.1')
    with TestClient(create_app(workspace, watch=False)) as client:
        assert client.get('/api/health').status_code == 200


def test_investigation_and_review_end_to_end_journey(protected):
    assert protected.post('/api/demo', headers=headers('admin')).status_code == 200

    listing = protected.get('/api/events', headers=headers('viewer'))
    assert listing.status_code == 200
    events = listing.json()['events']
    assert len(events) > 0
    event_id = events[0]['event_id']

    detail_resp = protected.get(f'/api/events/{event_id}', headers=headers('viewer'))
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail['event_id'] == event_id
    assert len(detail['revision']) == 64
    baseline_id = detail['baseline_scene_ids'][0]
    after_id = detail['evidence'][-1]['scene_id']

    for scene_id in (baseline_id, after_id):
        preview = protected.get(f'/api/scenes/{scene_id}/preview?product=false_color', headers=headers('viewer'))
        assert preview.status_code == 200
        assert preview.headers['content-type'] == 'image/png'

    review_resp = protected.post(
        f'/api/events/{event_id}/reviews',
        headers=headers('analyst'),
        json={'decision': 'accept', 'note': 'Committed via E2E test', 'revision': detail['revision'], 'reviewer': 'Ignored'},
    )
    assert review_resp.status_code == 200
    assert review_resp.json()['review']['reviewer'] == 'Analyst'

    updated = protected.get(f'/api/events/{event_id}', headers=headers('viewer')).json()
    assert updated['status'] == 'reviewed'
    assert updated['reviews'][0]['note'] == 'Committed via E2E test'


def test_demo_and_mock_routes_disabled_by_default(workspace):
    settings = Settings(data_dir=workspace, watch=False,
                        principals=tuple(Principal(name=role.title(), role=role, token=token) for role, token in TOKENS.items()))
    with TestClient(create_app(settings=settings)) as client:
        assert client.post('/api/demo', headers=headers('admin')).status_code == 404
        assert client.get('/api/analyst/events/demo-riverbend', headers=headers('viewer')).status_code in {403, 404}
        assert client.post('/api/analyst/search', json={}, headers=headers('viewer')).status_code in {403, 404}
        assert client.get('/api/capabilities').json()['demo_routes_enabled'] is False
        assert client.get('/docs').status_code == 404
        assert client.get('/openapi.json').status_code == 404