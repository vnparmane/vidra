import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from earthwatch.demo import scene_payload
from earthwatch.web.assets import ANALYST_ASSETS, ASSETS


def wait_until(callback, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = callback()
            if value:
                return value
        except httpx.TransportError:
            pass
        time.sleep(0.05)
    raise AssertionError('Live integration condition did not become ready')


def test_authenticated_server_worker_and_cli_recovery(workspace):
    root = Path(workspace)
    data = root / 'live'
    token = secrets.token_urlsafe(32)
    environment = {**os.environ, 'EARTHWATCH_POLL_SECONDS': '0.05',
                   'EARTHWATCH_API_KEYS': json.dumps([{'name': 'Integration admin', 'role': 'admin', 'token': token}])}
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    log_path = root / 'server.log'
    with log_path.open('w', encoding='utf-8') as log:
        process = subprocess.Popen([sys.executable, '-m', 'earthwatch', '--data', str(data), '--demo', '--port', str(port)],
                                   env=environment, stdout=log, stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=2, trust_env=False) as client:
                wait_until(lambda: client.get('/api/capabilities').status_code == 200)
                assert client.get('/api/health').status_code == 401
                for name in ASSETS:
                    path = '/' if name == 'index.html' else '/static/' + name
                    assert client.get(path).status_code == 200
                client.headers['Authorization'] = 'Bearer ' + token
                health = client.get('/api/health').json()
                assert health['counts']['scenes'] == 18
                assert health['actor'] == 'Integration admin'
                assert health['worker']['running'] is True
                assert client.get('/analyst').status_code == 200
                for name in ANALYST_ASSETS:
                    if name != 'index.html':
                        assert client.get('/analyst-assets/' + name).status_code == 200
                shell_result = client.post('/api/analyst/search', json={'query': 'construction'}).json()
                assert shell_result['data_mode'] == 'mock'
                shell_event = shell_result['items'][0]['event']
                shell_endpoint = '/api/analyst/events/' + shell_event['event_id']
                shell_detail = client.get(shell_endpoint).json()
                shell_image = client.get(shell_result['items'][0]['preview_path'])
                assert shell_image.content.startswith(b'\x89PNG\r\n\x1a\n')
                shell_review = client.post(shell_endpoint + '/reviews', json={
                    'decision': 'accept', 'note': 'Synthetic shell integration check.',
                    'evidence_revision': shell_event['evidence_revision']})
                assert shell_review.status_code == 200
                shell_arrival = client.post(shell_endpoint + '/simulate-arrival').json()
                assert shell_arrival['processing_executed'] is False
                assert len(shell_arrival['affected_pairs']) == 1
                shell_export = client.get(shell_endpoint + '/export').json()
                assert shell_export['investigation']['review_stale'] is True
                assert shell_export['investigation']['event']['evidence_revision'] != shell_detail['event']['evidence_revision']
                assert client.get('/api/health').json()['counts']['scenes'] == 18
                response = client.get('/api/events', params={'q': 'persistent construction since 2025'})
                assert response.status_code == 200
                event = response.json()['events'][0]
                endpoint = '/api/events/' + event['event_id']
                detail = client.get(endpoint).json()
                history = client.get(endpoint + '/history').json()
                snapshot_path = endpoint + '/history/' + str(history[0]['version_id'])
                snapshot = client.get(snapshot_path).json()
                image = client.get('/api/scenes/' + detail['scenes'][-1]['scene_id'] + '/preview',
                                   params={'product': 'change', 'kind': event['event_type']})
                assert image.content.startswith(b'\x89PNG\r\n\x1a\n')
                exported = client.get(endpoint + '/export').json()
                assert exported['type'] == 'Feature'
                assert exported['properties']['synthetic'] is True
                assert exported['properties']['confidence'] is None
                assert client.get(endpoint + '/graph').json()['nodes']
                reviewed = client.post(endpoint + '/reviews', json={
                    'decision': 'accept', 'reviewer': 'Untrusted name',
                    'note': 'Synthetic integration audit, not scientific validation.', 'revision': event['revision']})
                assert reviewed.status_code == 200
                assert reviewed.json()['review']['reviewer'] == 'Integration admin'
                assert client.get(snapshot_path).json() == snapshot
                alert = client.get('/api/activity').json()['alerts'][0]
                acknowledged = client.post(f"/api/alerts/{alert['alert_id']}/acknowledge")
                assert acknowledged.json()['actor'] == 'Integration admin'
                assert client.get('/api/events', params={'q': 'construction within 5 km of protected forests'}).status_code == 422

                site_response = client.post('/api/sites', json={'name': 'Live worker · synthetic', 'bbox': [1, 1, 2, 2]})
                assert site_response.status_code == 201
                site = site_response.json()
                payload = scene_payload(site, 0, size=8)
                incoming = data / 'inbox' / 'observation.partial'
                incoming.write_text(json.dumps(payload), encoding='utf-8')
                incoming.replace(incoming.with_suffix('.json'))
                wait_until(lambda: len(client.get(f"/api/sites/{site['site_id']}/scenes").json()) == 1)
                queued = client.post('/api/scenes/queue', json=scene_payload(site, 1, size=8))
                assert queued.status_code == 202
                task_id = queued.json()['task_id']
                wait_until(lambda: client.get('/api/queue/' + task_id).json()['state'] == 'completed')
                assert client.get('/api/health').json()['counts']['scenes'] == 20
                assert client.get('/api/integrity').json()['healthy'] is True
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    # POSIX terminate() delivers SIGTERM and uvicorn exits gracefully. On Windows
    # terminate() calls TerminateProcess, which cannot be observed as a signal, so
    # only "the process exited" is checkable there. The graceful-shutdown assertion
    # stays POSIX-only on purpose rather than being silently weakened for everyone.
    if os.name == 'nt':
        assert process.returncode is not None, log_path.read_text(encoding='utf-8')[-2000:]
    else:
        assert process.returncode in (0, -signal.SIGTERM), log_path.read_text(encoding='utf-8')[-2000:]
        assert "Application shutdown complete." in log_path.read_text(encoding='utf-8')

    def cli(*arguments):
        return subprocess.run([sys.executable, '-m', 'earthwatch', *arguments], env=environment,
                              capture_output=True, text=True, encoding='utf-8', timeout=30)

    backup = root / 'backup'
    restored = root / 'restored'
    for arguments in [('--data', str(data), '--backup', str(backup)),
                      ('--data', str(restored), '--restore', str(backup))]:
        result = cli(*arguments)
        assert result.returncode == 0, result.stdout + result.stderr
    integrity = cli('--data', str(restored), '--integrity')
    assert integrity.returncode == 0, integrity.stderr
    assert json.loads(integrity.stdout)['checked_scenes'] == 20
    next((restored / 'rasters').glob('*.npz')).unlink()
    damaged = cli('--data', str(restored), '--integrity')
    assert damaged.returncode == 2
    assert json.loads(damaged.stdout)['healthy'] is False