import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_analyst_frontend import PageIdentifiers


def test_catalog_assets_are_local_and_routes_are_bounded(client):
    page = client.get("/catalog")
    assert page.status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]
    parser = PageIdentifiers()
    parser.feed(page.text)
    assert len(parser.ids) == len(set(parser.ids))
    assert all(source.startswith("/catalog-assets/") for source in parser.sources if source)
    assert 'role="note"' in page.text and 'aria-live="polite"' in page.text
    assert "prefers-reduced-motion" in client.get("/catalog-assets/style.css").text
    assert client.get("/catalog-assets/app.js").status_code == 200
    for name in ("index.html", "missing.js", "%2e%2e%2fmain.py"):
        assert client.get("/catalog-assets/" + name).status_code == 404
    assert "href=\"/catalog\"" in client.get("/analyst").text


def test_catalog_frontend_runtime(workspace):
    if not shutil.which("deno"):
        pytest.skip("Deno unavailable; catalog browser-module verification is open")
    target = Path(workspace) / "catalog-browser"
    target.mkdir()
    (target / "app.js").write_text(Path("earthwatch/web/catalog/app.js.txt").read_text())
    (target / "catalog_test.js").write_text(Path("tests/catalog_frontend_test.js.txt").read_text())
    for arguments in (["check", str(target / "app.js")], ["test", str(target / "catalog_test.js")]):
        command = ["deno", arguments[0], "--no-config", "--no-remote", "--no-npm", arguments[1]]
        result = subprocess.run(command, capture_output=True, text=True, timeout=40)
        assert result.returncode == 0, result.stdout + result.stderr