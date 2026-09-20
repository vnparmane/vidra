import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest


class IdentifierParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.identifiers = []

    def handle_starttag(self, tag, attributes):
        identifier = dict(attributes).get('id')
        if identifier:
            self.identifiers.append(identifier)


def test_frontend_runtime_regressions(workspace):
    if not shutil.which('deno'):
        pytest.skip('Deno is not installed; browser-module runtime checks unavailable')
    target = Path(workspace) / 'frontend'
    target.mkdir()
    for path in Path('earthwatch/web/assets').glob('*.js.txt'):
        (target / path.name.removesuffix('.txt')).write_text(path.read_text())
    parser = IdentifierParser()
    parser.feed(Path('earthwatch/web/assets/index.html.txt').read_text())
    (target / 'fixture.js').write_text('export const ids = ' + json.dumps(parser.identifiers) + ';\n')
    (target / 'frontend_test.js').write_text(Path('tests/frontend_test.js.txt').read_text())
    checked = subprocess.run(['deno', 'check', '--no-config', '--no-remote', '--no-npm', str(target / 'app.js')],
                             capture_output=True, text=True, timeout=30)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    result = subprocess.run(['deno', 'test', '--no-config', '--no-remote', '--no-npm', str(target / 'frontend_test.js')],
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr