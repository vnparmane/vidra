import argparse
import json
from pathlib import Path

from earthwatch.demo import DATES, scene_payload


def main():
    parser = argparse.ArgumentParser(description='Generate an explicitly synthetic scene JSON for an existing site')
    parser.add_argument('--site-id', required=True)
    parser.add_argument('--bbox', nargs=4, type=float, required=True, metavar=('WEST', 'SOUTH', 'EAST', 'NORTH'))
    parser.add_argument('--sequence', type=int, choices=range(len(DATES)), required=True)
    parser.add_argument('--output', default='examples/scene.json')
    arguments = parser.parse_args()
    output = Path(arguments.output)
    if output.is_absolute() or '..' in output.parts:
        parser.error('Output must be relative to the workspace')
    output.parent.mkdir(parents=True, exist_ok=True)
    site = {'site_id': arguments.site_id, 'bbox': arguments.bbox}
    payload = scene_payload(site, arguments.sequence)
    temporary = output.with_suffix('.partial')
    temporary.write_text(json.dumps(payload))
    temporary.replace(output)
    print(f'Synthetic scene written to {output}; not real satellite data.')


if __name__ == '__main__':
    main()