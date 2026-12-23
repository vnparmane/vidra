import ast
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from earthwatch.api.app import create_app
from earthwatch.web.assets import ASSETS, check_assets


def test_all_declared_assets_and_module_imports_are_complete():
    assert check_assets()['assets'] == 8
    import re
    root = Path('earthwatch/web/assets')
    for name in ASSETS:
        text = (root / (name + '.txt')).read_text(encoding='utf-8')
        assert text.strip()
        for imported in re.findall(r'from\s+"\./([a-z.]+)"', text):
            assert imported in ASSETS
            assert (root / (imported + '.txt')).is_file()


def test_domain_does_not_depend_on_http_or_database():
    forbidden = {'fastapi', 'starlette', 'httpx', 'sqlite3', 'repositories', 'services', 'storage', 'api'}
    for path in Path('earthwatch/domain').rglob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or '']
            else:
                continue
            assert not any(set(name.split('.')) & forbidden for name in names), str(path)


def test_application_import_has_no_filesystem_side_effects(workspace):
    location = str(Path(workspace) / 'must-not-exist')
    environment = {**os.environ, 'EARTHWATCH_DATA': location}
    result = subprocess.run([sys.executable, '-c', 'import earthwatch.main'], env=environment,
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert not Path(location).exists()


def test_provider_and_analyzer_are_injectable(workspace):
    class FakeProvider:
        def discover(self, query):
            return {'items': [], 'metadata_only': True, 'name': query.name}

    class EmptyAnalyzer:
        def analyze(self, site, scenes):
            return [], []

    from earthwatch.config import Settings
    settings = Settings(data_dir=workspace, watch=False, allow_insecure_local_dev=True, enable_demo_routes=True)
    with TestClient(create_app(settings=settings, provider=FakeProvider(), analyzer=EmptyAnalyzer())) as client:
        response = client.post('/api/discover', json={'name': 'adapter', 'bbox': [1, 1, 2, 2],
                                                    'start': '2025-01-01T00:00:00Z', 'end': '2025-02-01T00:00:00Z'})
        assert response.json()['name'] == 'adapter'
        client.post('/api/demo')
        assert client.get('/api/health').json()['counts']['scenes'] == 18
        assert client.get('/api/events').json()['events'] == []


def test_static_routes_reject_unknown_and_traversal(client):
    for path in ['/static/missing.js', '/static/secrets.py', '/static/%2e%2e%2fmain.py']:
        assert client.get(path).status_code == 404
    for name, media_type in ASSETS.items():
        response = client.get('/' if name == 'index.html' else '/static/' + name)
        assert response.status_code == 200
        assert response.headers['content-type'].startswith(media_type)