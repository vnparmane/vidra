import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from earthwatch.demo import scene_payload
from earthwatch.domain.errors import IntegrityFailure
from earthwatch.domain.models import SceneInput, SiteInput
from earthwatch.storage.maintenance import MaintenanceService
from earthwatch.composition import Store


def test_reconciliation_detects_missing_corrupt_and_orphans(client, site):
    store = client.app.state.store
    for sequence in range(2):
        assert client.post('/api/scenes', json=scene_payload(site, sequence, size=8)).status_code == 201
    assert store.maintenance.reconcile()['healthy'] is True
    scenes = store.scenes(site['site_id'])
    (store.root / scenes[0]['storage_uri']).unlink()
    (store.root / scenes[1]['storage_uri']).write_bytes(b'not-an-array')
    orphan = store.root / 'rasters' / ('f' * 64 + '.npz')
    orphan.write_bytes(b'orphan')
    report = store.maintenance.reconcile()
    assert report['healthy'] is False
    assert report['missing'] == [scenes[0]['storage_uri']]
    assert report['corrupt'] == [scenes[1]['storage_uri']]
    assert report['orphans'] == ['rasters/' + orphan.name]
    assert report['mutated'] is False
    assert orphan.exists()
    assert client.get(f"/api/scenes/{scenes[1]['scene_id']}/preview").status_code == 503


def test_rolled_back_ingestion_orphan_is_visible_and_retry_recovers(client, site):
    store = client.app.state.store
    payload = SceneInput.model_validate(scene_payload(site, 0, size=8))
    with patch.object(store.analyzer, 'analyze', side_effect=RuntimeError('fail')):
        with pytest.raises(RuntimeError):
            store.ingest(payload)
    report = store.maintenance.reconcile()
    assert report['checked_scenes'] == 0 and len(report['orphans']) == 1
    store.ingest(payload)
    assert store.maintenance.reconcile()['orphans'] == []


def test_backup_restore_round_trip_includes_history_and_pending_queue(workspace):
    source = Store(str(Path(workspace) / 'source'))
    site = source.create_site(SiteInput(name='backup test', bbox=[1, 1, 2, 2]))
    for sequence in range(5):
        source.ingest(SceneInput.model_validate(scene_payload(site, sequence, size=8)))
    queued = source.queue.enqueue(SceneInput.model_validate(scene_payload(site, 5, size=8)))
    task = source.queue_repository.claim()
    assert task['task_id'] == queued['task_id']
    backup = str(Path(workspace) / 'backup')
    result = source.maintenance.backup(backup)
    assert result['scenes'] == 5
    restored_dir = str(Path(workspace) / 'restored')
    MaintenanceService.restore(backup, restored_dir)
    restored = Store(restored_dir)
    assert restored.database.counts() == source.database.counts()
    event = restored.events()[0]
    assert restored.event_repository.history(event['event_id']) == source.event_repository.history(event['event_id'])
    assert restored.maintenance.reconcile()['healthy'] is True
    assert restored.queue_repository.get(queued['task_id'])['state'] == 'queued'
    assert restored.process_inbox()['outcomes'] == ['completed']
    assert len(restored.scenes(site['site_id'])) == 6
    assert len(source.scenes(site['site_id'])) == 5


def test_corrupted_backup_is_rejected_without_partial_restore(workspace):
    source = Store(str(Path(workspace) / 'source'))
    backup = str(Path(workspace) / 'backup')
    source.maintenance.backup(backup)
    (Path(backup) / 'catalog.sqlite3').write_bytes(b'corruption')
    destination = str(Path(workspace) / 'restore')
    with pytest.raises(IntegrityFailure):
        MaintenanceService.restore(backup, destination)
    assert not Path(destination).exists()


def test_backup_and_restore_paths_cannot_overwrite_active_data(workspace):
    source = Store(str(Path(workspace) / 'source'))
    with pytest.raises(ValueError):
        source.maintenance.backup(str(source.root / 'backup'))
    with pytest.raises(ValueError):
        source.maintenance.backup(workspace)
    with pytest.raises(ValueError):
        source.maintenance.backup('../outside')
    backup = str(Path(workspace) / 'backup')
    source.maintenance.backup(backup)
    with pytest.raises(ValueError):
        MaintenanceService.restore(backup, str(source.root))
    manifest = Path(backup) / 'manifest.json'
    document = json.loads(manifest.read_text())
    document['files']['../outside'] = 'invalid'
    manifest.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        MaintenanceService.restore(backup, str(Path(workspace) / 'unsafe'))


def test_legacy_unversioned_database_migrates_without_losing_data(workspace):
    store = Store(workspace)
    site = store.create_site(SiteInput(name='legacy', bbox=[1, 1, 2, 2]))
    store.ingest(SceneInput.model_validate(scene_payload(site, 0, size=8)))
    with closing(sqlite3.connect(store.database.path)) as connection:
        for table in ['event_versions', 'queue', 'alert_acknowledgments']:
            connection.execute(f'DROP TABLE {table}')
        connection.execute('PRAGMA user_version=0')
        connection.commit()
    reopened = Store(workspace)
    assert len(reopened.scenes(site['site_id'])) == 1
    with reopened.connect() as connection:
        assert connection.execute('PRAGMA user_version').fetchone()[0] == 5
    assert reopened.queue_repository.list() == []


def test_future_schema_refuses_implicit_downgrade(workspace):
    store = Store(workspace)
    with closing(sqlite3.connect(store.database.path)) as connection:
        connection.execute('PRAGMA user_version=999')
        connection.commit()
    with pytest.raises(ValueError, match='newer'):
        Store(workspace)


def test_backup_missing_required_raster_is_rejected_even_with_valid_manifest(workspace):
    source = Store(str(Path(workspace) / 'source'))
    site = source.create_site(SiteInput(name='snapshot', bbox=[1, 1, 2, 2]))
    source.ingest(SceneInput.model_validate(scene_payload(site, 0, size=8)))
    backup = str(Path(workspace) / 'backup')
    source.maintenance.backup(backup)
    manifest_path = Path(backup) / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    for uri in list(manifest['files']):
        if uri.startswith('rasters/'):
            del manifest['files'][uri]
    manifest_path.write_text(json.dumps(manifest))
    target = str(Path(workspace) / 'missing-raster')
    with pytest.raises(IntegrityFailure, match='referenced rasters'):
        MaintenanceService.restore(backup, target)
    assert not Path(target).exists()


@pytest.mark.parametrize('manifest', [None, [], {'format': 'earthwatch-backup-v1', 'files': None}])
def test_malformed_backup_manifest_fails_cleanly(workspace, manifest):
    folder = Path(workspace) / 'bad-backup'
    folder.mkdir()
    (folder / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(IntegrityFailure):
        MaintenanceService.restore(str(folder), str(Path(workspace) / 'restored'))


@pytest.mark.parametrize('product,expected_reads', [('false_color', 1), ('change', 3)])
def test_preview_reads_only_required_rasters(client, site, product, expected_reads):
    store = client.app.state.store
    for sequence in range(5):
        store.ingest(SceneInput.model_validate(scene_payload(site, sequence, size=8)))
    with patch.object(store.storage, 'read', wraps=store.storage.read) as reader:
        response = client.get(f"/api/scenes/{site['site_id']}-4/preview", params={'product': product})
    assert response.status_code == 200
    assert reader.call_count == expected_reads