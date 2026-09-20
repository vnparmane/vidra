import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from earthwatch.analysis import indices, summarize
from earthwatch.demo import scene_payload
from earthwatch.main import create_app
from earthwatch.models import SceneInput
from earthwatch.common import MAX_UPLOAD_BYTES
from earthwatch.composition import Store


def ingest(client, site, sequence, **changes):
    payload = scene_payload(site, sequence, size=8)
    payload.update(changes)
    response = client.post('/api/scenes', json=payload)
    assert response.status_code == 201, response.text
    return response.json(), payload


def series(client, site, order=(0, 1, 2, 3, 4)):
    for sequence in order:
        ingest(client, site, sequence)
    return client.get('/api/events').json()['events']


def built_event(client):
    events = client.get('/api/events?event_type=built_up_signal').json()['events']
    assert len(events) == 1
    return events[0]


def test_empty_product_and_static_assets(client):
    health = client.get('/api/health').json()
    assert health['counts']['scenes'] == 0
    assert health['policy']['calibrated'] is False
    page = client.get('/')
    assert page.status_code == 200
    assert "script-src 'self'" in page.headers['content-security-policy']
    for asset in ['app.js', 'style.css']:
        assert client.get('/static/' + asset).status_code == 200
    assert client.get('/openapi.json').status_code == 200
    assert client.get('/api/events').json()['events'] == []


def test_ingestion_observation_and_idempotency(client, site):
    result, payload = ingest(client, site, 0)
    assert result['scene']['summary']['usable_fraction'] == 1
    assert result['scene']['summary']['ndvi'] > 0.6
    assert result['scene']['pixel_size_degrees'] == pytest.approx([0.0125, 0.0125])
    duplicate = client.post('/api/scenes', json=payload)
    assert duplicate.status_code == 200
    assert duplicate.json()['duplicate'] is True
    payload['bands']['red'][0][0] = 0.9
    assert client.post('/api/scenes', json=payload).status_code == 409
    assert client.get('/api/health').json()['counts']['observations'] == 1
    assert len(client.get('/api/activity').json()['jobs']) == 1
    assert client.get('/api/sites/' + site['site_id'] + '/scenes').json()[0]['digest']


def test_baselines_then_candidates_then_confirmation(client, site):
    series(client, site, order=(0, 1))
    assert client.get('/api/events').json()['events'] == []
    ingest(client, site, 2)
    event = built_event(client)
    assert event['status'] == 'review'
    assert event['confidence'] is None
    detail = client.get('/api/events/' + event['event_id']).json()
    assert len(detail['candidates']) == 1
    assert detail['candidates'][0]['model_probability'] is None
    ingest(client, site, 3)
    assert built_event(client)['status'] == 'review'
    ingest(client, site, 4)
    event = built_event(client)
    assert event['status'] == 'confirmed'
    assert event['confirming_dates'] == 3
    assert event['duration_days'] >= 60
    assert event['persistence'] == 1
    assert event['synthetic'] is True
    assert event['geometry']['coordinates'][0][0] == event['geometry']['coordinates'][0][-1]


def test_no_change_yields_no_candidate(client, site):
    for sequence in range(5):
        payload = scene_payload(site, 0, size=8)
        payload['scene_id'] = f'no-change-{sequence}'
        payload['acquired_at'] = f'2025-0{sequence + 1}-10T00:00:00Z'
        assert client.post('/api/scenes', json=payload).status_code == 201
    counts = client.get('/api/health').json()['counts']
    assert counts['candidates'] == 0
    assert counts['events'] == 0


def test_contradiction_removes_confirmation_and_updates_alert(client, site):
    series(client, site)
    original = built_event(client)
    baseline = scene_payload(site, 0, size=8)['bands']
    ingest(client, site, 5, bands=baseline)
    event = built_event(client)
    assert event['event_id'] == original['event_id']
    assert event['status'] == 'contradicted'
    assert event['evidence'][-1]['outcome'] == 'contradicts'
    alerts = [item for item in client.get('/api/activity').json()['alerts'] if item['event_id'] == event['event_id']]
    assert alerts[0]['previous_status'] == 'confirmed'
    assert alerts[0]['status'] == 'contradicted'
    assert all(item['current_status'] == 'contradicted' for item in alerts)


def test_clouds_are_unknown_not_confirmation_or_contradiction(client, site):
    series(client, site)
    original = built_event(client)
    ingest(client, site, 5, valid_mask=np.zeros((8, 8), dtype=bool).tolist())
    event = built_event(client)
    assert event['status'] == 'confirmed'
    assert event['confirming_dates'] == original['confirming_dates']
    assert event['last_confirmed'] == original['last_confirmed']
    assert event['revision'] != original['revision']
    assert event['evidence'][-1]['outcome'] == 'unknown'
    assert event['evidence'][-1]['ndvi'] is None


def test_clouds_over_event_abstain_even_when_whole_scene_usable(client, site):
    series(client, site)
    mask = np.ones((8, 8), dtype=bool)
    mask[2:6, 2:6] = False
    ingest(client, site, 5, valid_mask=mask.tolist())
    event = built_event(client)
    assert event['evidence'][-1]['usable_fraction'] >= 0.6
    assert event['evidence'][-1]['outcome'] == 'unknown'


def test_spatially_disjoint_changes_do_not_confirm_same_event(client, site):
    series(client, site, order=(0, 1, 2))
    payload = scene_payload(site, 0, size=8)
    for band, value in [('red', .29), ('nir', .27), ('swir', .39)]:
        arrays = np.asarray(payload['bands'][band])
        arrays[:2, :] = value
        payload['bands'][band] = arrays.tolist()
    ingest(client, site, 3, bands=payload['bands'])
    event = built_event(client)
    assert event['status'] == 'contradicted'
    assert event['confirming_dates'] == 1
    assert event['evidence'][-1]['spatial_overlap'] == 0


def test_out_of_order_ingestion_recomputes_chronologically(client, site):
    series(client, site, order=(4, 2, 0, 3, 1))
    event = built_event(client)
    assert event['status'] == 'confirmed'
    assert event['first_detected'].startswith('2025-06-10')
    assert event['baseline_scene_ids'] == [f"{site['site_id']}-0", f"{site['site_id']}-1"]
    assert [item['timestamp'] for item in event['evidence']] == sorted(item['timestamp'] for item in event['evidence'])


def test_late_baseline_can_withdraw_an_event(client, site):
    series(client, site)
    old = built_event(client)
    for month in (1, 2):
        ingest(client, site, 2, scene_id=f'late-baseline-{month}', acquired_at=f'2024-0{month}-10T00:00:00Z')
    event = built_event(client)
    assert event['event_id'] == old['event_id']
    assert event['status'] == 'withdrawn'
    assert client.get('/api/events?status=confirmed').json()['events'] == []


def test_review_is_auditable_and_becomes_stale(client, site):
    series(client, site)
    event = built_event(client)
    payload = {'decision': 'accept', 'reviewer': 'Researcher', 'note': 'Consistent observations; investigate cause.', 'revision': event['revision']}
    response = client.post(f"/api/events/{event['event_id']}/reviews", json=payload)
    assert response.status_code == 200
    assert response.json()['status'] == 'reviewed'
    assert response.json()['machine_status'] == 'confirmed'
    ingest(client, site, 5)
    current = built_event(client)
    assert current['status'] == 'confirmed'
    assert current['review_stale'] is True
    assert client.post(f"/api/events/{event['event_id']}/reviews", json=payload).status_code == 409
    detail = client.get(f"/api/events/{event['event_id']}").json()
    assert len(detail['reviews']) == 1
    assert detail['reviews'][0]['note'] == payload['note']


def test_rejection_is_separate_from_machine_evidence(client, site):
    series(client, site)
    event = built_event(client)
    response = client.post(f"/api/events/{event['event_id']}/reviews", json={
        'decision': 'reject', 'reviewer': 'Analyst', 'note': 'Confounding bare soil signal', 'revision': event['revision']})
    assert response.json()['status'] == 'rejected'
    assert response.json()['machine_status'] == 'confirmed'
    found = client.get('/api/events?q=persistent%20construction').json()['events']
    assert found == []


def test_duration_and_independent_dates(client, site):
    series(client, site, order=(0, 1))
    for sequence, day in [(2, 10), (3, 11), (4, 12)]:
        ingest(client, site, sequence, acquired_at=f'2025-06-{day}T00:00:00Z')
    assert built_event(client)['status'] == 'review'
    payload = scene_payload(site, 5, size=8)
    payload['acquired_at'] = '2025-06-12T12:00:00Z'
    assert client.post('/api/scenes', json=payload).status_code == 409


def test_timezone_normalization(client, site):
    ingest(client, site, 0, acquired_at='2025-01-11T01:00:00+02:00')
    payload = scene_payload(site, 1, size=8)
    payload['acquired_at'] = '2025-01-10T12:00:00Z'
    assert client.post('/api/scenes', json=payload).status_code == 409


@pytest.mark.parametrize('query', [
    'persistent construction within 5 km of protected forests since 2025',
    'construction in Mumbai', 'construction not confirmed', 'construction since 2025-06-01',
    'construction before 2025', 'construction or vegetation loss', 'construction since 3025',
    'show everything', 'confirmed events since 2025; DROP TABLE events',
])
def test_search_abstains_on_unsupported_constraints(client, query):
    assert client.get('/api/events', params={'q': query}).status_code == 422


def test_search_filters_and_envelopes(client, site):
    series(client, site)
    response = client.get('/api/events', params={'q': 'persistent construction since 2025'})
    assert response.status_code == 200
    assert len(response.json()['events']) == 1
    assert response.json()['interpreted_filters']['event_type'] == 'built_up_signal'
    assert client.get('/api/events?bbox=1,1,2,2').json()['events'] == []
    assert len(client.get('/api/events?bbox=72,23,72.1,23.1').json()['events']) == 2
    assert client.get('/api/events?bbox=bad').status_code == 422
    assert client.get('/api/events?bbox=nan,1,2,3').status_code == 422
    assert client.get('/api/events?q=confirmed%20events&status=rejected').status_code == 422
    assert client.get('/api/events?since=2025-01-01T00:00:00').status_code == 422


@pytest.mark.parametrize('changes', [
    {'acquired_at': '2099-01-01T00:00:00Z'},
    {'acquired_at': '2025-01-01T00:00:00'},
    {'crs': 'EPSG:3857'}, {'processing_level': 'raw'},
    {'scene_id': '../../bad'}, {'sensor': '   '},
    {'valid_mask': [[True]]}, {'unexpected': 1},
    {'bbox': [72, 23, 72, 24]},
])
def test_invalid_metadata_rejected(client, site, changes):
    payload = scene_payload(site, 0, size=8)
    payload.update(changes)
    assert client.post('/api/scenes', json=payload).status_code == 422
    assert client.get('/api/health').json()['counts']['scenes'] == 0


@pytest.mark.parametrize('failure', ['nan', 'range', 'ragged', 'missing', 'oversized', 'shape'])
def test_invalid_arrays_rejected(client, site, failure):
    payload = scene_payload(site, 0, size=8)
    if failure == 'nan':
        payload['bands']['red'][0][0] = float('nan')
    elif failure == 'range':
        payload['bands']['red'][0][0] = 5
    elif failure == 'ragged':
        payload['bands']['red'][0].pop()
    elif failure == 'missing':
        del payload['bands']['nir']
    elif failure == 'oversized':
        payload['bands']['red'] = np.ones((129, 4)).tolist()
    else:
        payload['bands']['red'] = np.ones((4, 4)).tolist()
    response = client.post('/api/scenes', content=json.dumps(payload), headers={'Content-Type': 'application/json'})
    assert response.status_code == 422


def test_sensor_grid_and_provenance_cannot_be_mixed(client, site):
    ingest(client, site, 0)
    for changes in [{'sensor': 'other-sensor'}, {'synthetic': False}, {'bbox': [71, 23, 72, 24]}]:
        payload = scene_payload(site, 1, size=8)
        payload.update(changes)
        assert client.post('/api/scenes', json=payload).status_code == 409
    payload = scene_payload(site, 1, size=12)
    assert client.post('/api/scenes', json=payload).status_code == 409


def test_missing_resources_and_invalid_identifiers(client):
    for path in ['/api/events/missing', '/api/sites/missing/scenes', '/api/scenes/missing/preview']:
        assert client.get(path).status_code == 404
    assert client.get('/api/events?site_id=missing').status_code == 404
    assert client.get('/api/scenes/missing/preview?product=invalid').status_code == 422


def test_previews_and_geojson_have_evidence(client, site):
    series(client, site)
    event = built_event(client)
    response = client.get('/api/events/' + event['event_id'] + '/export')
    feature = response.json()
    assert response.headers['content-type'].startswith('application/geo+json')
    assert feature['geometry']['type'] == 'Polygon'
    assert feature['properties']['confidence'] is None
    assert feature['properties']['synthetic'] is True
    assert len(feature['properties']['scenes']) == 5
    assert feature['properties']['candidates']
    response = client.get(f"/api/scenes/{site['site_id']}-4/preview?product=change")
    image = Image.open(io.BytesIO(response.content))
    assert image.size == (512, 512)
    assert image.getpixel((256, 256)) == (84, 242, 180)


def test_upload_limit_and_local_origin_guard(client):
    assert client.post('/api/scenes', content=b' ' * (MAX_UPLOAD_BYTES + 1)).status_code == 413
    assert client.post('/api/demo', headers={'Origin': 'https://evil.example'}).status_code == 403
    assert client.post('/api/demo', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert client.get('/api/health', headers={'Host': 'attacker.example'}).status_code == 400
    assert client.post('/api/sites', json={'name': 'Allowed', 'bbox': [1, 1, 2, 2]}, headers={'Origin': 'http://testserver'}).status_code == 201


def test_inbox_records_failure_and_replay_is_safe(client, site):
    store = client.app.state.store
    payload = scene_payload(site, 0, size=8)
    (store.root / 'inbox' / 'scene.json').write_text(json.dumps(payload))
    (store.root / 'inbox' / 'bad.json').write_text('{broken')
    assert client.post('/api/inbox/process').status_code == 200
    assert len(list((store.root / 'processed').glob('*.json'))) == 1
    assert len(list((store.root / 'failed').glob('*.json'))) == 1
    assert any(job['status'] == 'failed' for job in client.get('/api/activity').json()['jobs'])
    (store.root / 'inbox' / 'retry.json').write_text(json.dumps(payload))
    client.post('/api/inbox/process')
    assert client.get('/api/health').json()['counts']['scenes'] == 1


def test_restart_retains_catalog_and_arrays(client, site):
    series(client, site)
    original = built_event(client)
    reopened = Store(str(client.app.state.store.root))
    assert reopened.events(event_type='built_up_signal')[0]['revision'] == original['revision']
    assert len(reopened.scenes(site['site_id'])) == 5
    assert reopened.preview(f"{site['site_id']}-4", 'change', 'built_up_signal').startswith(b'\x89PNG')


def test_concurrent_duplicate_ingestion_is_serialized(client, site):
    store = client.app.state.store
    payload = SceneInput.model_validate(scene_payload(site, 0, size=8))
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(lambda _: store.ingest(payload), range(4)))
    assert sum(not result['duplicate'] for result in results) == 1
    assert len(store.scenes(site['site_id'])) == 1


def test_atomic_catalog_rollback_on_analysis_failure(client, site):
    payload = scene_payload(site, 0, size=8)
    with patch.object(client.app.state.store.analyzer, 'analyze', side_effect=RuntimeError('analysis failed')):
        with pytest.raises(RuntimeError, match='analysis failed'):
            client.app.state.store.ingest(SceneInput.model_validate(payload))
    assert client.get('/api/health').json()['counts']['scenes'] == 0
    assert client.get('/api/health').json()['counts']['observations'] == 0
    assert client.post('/api/scenes', json=payload).status_code == 201


def test_indices_exclude_zero_denominators():
    arrays = {band: np.zeros((4, 4)) for band in ['red', 'green', 'nir', 'swir']}
    arrays['valid_mask'] = np.ones((4, 4), dtype=bool)
    assert not indices(arrays)['valid'].any()
    assert summarize(arrays) == {'usable_fraction': 0.0, 'ndvi': None, 'ndbi': None, 'ndwi': None}


def test_synthetic_fixture_is_idempotent(client):
    assert client.post('/api/demo').json()['added_scenes'] == 18
    alerts = len(client.get('/api/activity').json()['alerts'])
    assert client.post('/api/demo').json()['added_scenes'] == 0
    events = client.get('/api/events').json()['events']
    assert len(events) == 5
    assert all(event['synthetic'] for event in events)
    assert any(event['status'] == 'contradicted' for event in events)
    assert len(client.get('/api/activity').json()['alerts']) == alerts


def test_discovery_is_metadata_only_and_cloud_filtered(client):
    payload = {'name': 'Discovery', 'bbox': [72, 23, 73, 24], 'start': '2025-01-01T00:00:00Z', 'end': '2025-02-01T00:00:00Z'}
    catalog = {'features': [
        {'id': 'clear', 'properties': {'eo:cloud_cover': 10, 'datetime': '2025-01-10T00:00:00Z'}, 'assets': {'red': {}}},
        {'id': 'cloudy', 'properties': {'eo:cloud_cover': 90}},
        {'id': 'unknown', 'properties': {}}
    ]}
    from earthwatch.providers.earth_search import EarthSearchProvider
    client.app.state.provider = EarthSearchProvider(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=catalog)))
    result = client.post('/api/discover', json=payload)
    assert result.status_code == 200
    assert result.json()['metadata_only'] is True
    assert [item['scene_id'] for item in result.json()['items']] == ['clear']
    assert client.get('/api/health').json()['counts']['scenes'] == 0
    client.app.state.provider = EarthSearchProvider(transport=httpx.MockTransport(lambda request: httpx.Response(503)))
    assert client.post('/api/discover', json=payload).status_code == 502
    payload['end'] = payload['start']
    assert client.post('/api/discover', json=payload).status_code == 422


def test_frontend_dom_contract():
    import re
    from html.parser import HTMLParser

    class PageParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.identifiers = []
            self.external_assets = []

        def handle_starttag(self, tag, attributes):
            attributes = dict(attributes)
            if 'id' in attributes:
                self.identifiers.append(attributes['id'])
            if tag in ('script', 'link', 'img'):
                asset = attributes.get('src') or attributes.get('href') or ''
                if asset.startswith(('http:', 'https:')):
                    self.external_assets.append(asset)

    html = Path('earthwatch/web/assets/index.html.txt').read_text()
    script = '\n'.join(path.read_text() for path in Path('earthwatch/web/assets').glob('*.js.txt'))
    parser = PageParser()
    parser.feed(html)
    assert len(parser.identifiers) == len(set(parser.identifiers))
    assert parser.external_assets == []
    dynamic_ids = set(re.findall(r'id="([a-z-]+)"', script))
    referenced_ids = set(re.findall(r'byId\("([a-z-]+)"\)', script))
    assert referenced_ids <= set(parser.identifiers) | dynamic_ids
    assert 'auth-open' in parser.identifiers


def test_non_square_preview_preserves_aspect_and_bounds_size(client, site):
    payload = scene_payload(site, 0, size=8)
    payload['bands'] = {key: [row[:4] for row in values] for key, values in payload['bands'].items()}
    payload['valid_mask'] = [row[:4] for row in payload['valid_mask']]
    assert client.post('/api/scenes', json=payload).status_code == 201
    image = Image.open(io.BytesIO(client.get(f"/api/scenes/{payload['scene_id']}/preview").content))
    assert image.size == (256, 512)


def test_event_detail_uses_one_read_snapshot_during_ingestion(client, site):
    series(client, site)
    store = client.app.state.store
    original = built_event(client)
    next_scene = SceneInput.model_validate(scene_payload(site, 5, size=8))
    read_scenes = store.catalog.scenes
    pending = True

    def interleave(connection, site_id, arrays=False):
        nonlocal pending
        if pending and not arrays:
            pending = False
            with ThreadPoolExecutor(max_workers=1) as worker:
                worker.submit(store.ingest, next_scene).result(timeout=10)
        return read_scenes(connection, site_id, arrays)

    with patch.object(store.catalog, 'scenes', side_effect=interleave):
        detail = store.event(original['event_id'])
    assert detail['revision'] == original['revision']
    assert len(detail['scenes']) == 5
    assert len(store.scenes(site['site_id'])) == 6
    assert built_event(client)['revision'] != original['revision']