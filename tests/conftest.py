import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from earthwatch.config import Settings
from earthwatch.main import create_app


@pytest.fixture
def workspace():
    Path('.test-data').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir='.test-data') as directory:
        yield os.path.relpath(directory)


@pytest.fixture
def client(workspace):
    settings = Settings(data_dir=workspace, watch=False, allow_insecure_local_dev=True, enable_demo_routes=True)
    with TestClient(create_app(settings=settings)) as connection:
        yield connection


@pytest.fixture
def site(client):
    response = client.post('/api/sites', json={'name': 'Test area', 'bbox': [72.0, 23.0, 72.1, 23.1]})
    assert response.status_code == 201
    return response.json()