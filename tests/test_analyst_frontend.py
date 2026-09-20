import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest


class PageIdentifiers(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.sources = []

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if attributes.get("id"):
            self.ids.append(attributes["id"])
        if tag in {"script", "link", "img"}:
            self.sources.append(attributes.get("src") or attributes.get("href"))


def test_analyst_module_runtime_and_static_accessibility(workspace):
    if not shutil.which("deno"):
        pytest.skip("Deno is unavailable; analyst browser-module checks cannot run")
    target = Path(workspace) / "analyst-browser"
    target.mkdir()
    root = Path("earthwatch/web/analyst")
    for source in root.glob("*.js.txt"):
        (target / source.name.removesuffix(".txt")).write_text(source.read_text())
    parser = PageIdentifiers()
    parser.feed((root / "index.html.txt").read_text())
    assert len(parser.ids) == len(set(parser.ids)), "Duplicate document identifiers"
    assert all(source.startswith("/analyst-assets/") for source in parser.sources if source)
    assert "role=\"note\"" in (root / "index.html.txt").read_text()
    assert "prefers-reduced-motion" in (root / "style.css.txt").read_text()
    (target / "fixture.js").write_text("export const ids = " + json.dumps(parser.ids) + ";\n")
    (target / "analyst_test.js").write_text(Path("tests/analyst_frontend_test.js.txt").read_text())
    check = subprocess.run(["deno", "check", "--no-config", "--no-remote", "--no-npm", str(target / "app.js")], capture_output=True, text=True, timeout=30)
    assert check.returncode == 0, check.stdout + check.stderr
    result = subprocess.run(["deno", "test", "--no-config", "--no-remote", "--no-npm", str(target / "analyst_test.js")], capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr