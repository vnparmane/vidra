import argparse
import json
import os

import uvicorn

from .config import Settings
from .demo import seed_demo
from .main import create_app
from .repositories.database import MIGRATIONS
from .storage.maintenance import MaintenanceService
from .composition import Store
from .web.assets import check_assets


def main():
    parser = argparse.ArgumentParser(description="Earthwatch modular research platform")
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--data', default=os.environ.get('EARTHWATCH_DATA', 'data'))
    parser.add_argument('--demo', action='store_true', help='Load clearly labeled synthetic observations')
    parser.add_argument('--no-watch', action='store_true', help='Disable background queue processing')
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument('--check', action='store_true', help='Check required assets without creating a catalog')
    commands.add_argument('--integrity', action='store_true', help='Read-only catalog/raster reconciliation')
    commands.add_argument('--backup', metavar='DIRECTORY', help='Write a consistent new backup directory')
    commands.add_argument('--restore', metavar='DIRECTORY', help='Restore a trusted backup into the new --data directory')
    commands.add_argument('--process-once', action='store_true', help='Stage inbox and process a queue batch, then exit')
    commands.add_argument('--reanalyze', metavar='SITE_ID', help='Recompute one site and record changed event snapshots')
    arguments = parser.parse_args()
    if not 1 <= arguments.port <= 65535:
        parser.error('Port must be between 1 and 65535')
    try:
        if arguments.check:
            result = {**check_assets(), 'schema_version': MIGRATIONS[-1][0]}
        elif arguments.restore:
            result = MaintenanceService.restore(arguments.restore, arguments.data)
        elif arguments.integrity or arguments.backup or arguments.process_once or arguments.reanalyze:
            settings = Settings.from_env(data_dir=arguments.data, watch=False)
            store = Store(settings=settings)
            if arguments.integrity:
                result = store.maintenance.reconcile()
            elif arguments.backup:
                result = store.maintenance.backup(arguments.backup)
            elif arguments.reanalyze:
                result = store.ingestion.reanalyze(arguments.reanalyze)
            else:
                result = store.process_inbox()
        else:
            if arguments.demo:
                os.environ.setdefault("EARTHWATCH_ENABLE_DEMO", "1")
            application = create_app(arguments.data, watch=not arguments.no_watch)
            if arguments.demo:
                print(seed_demo(application.state.store))
            uvicorn.run(
                application,
                host=application.state.settings.bind_host,
                port=arguments.port,
                workers=1,
                proxy_headers=True,
                forwarded_allow_ips=os.environ.get("EARTHWATCH_FORWARDED_ALLOW_IPS", "127.0.0.1"),
            )
            return
        print(json.dumps(result, indent=2))
        if arguments.integrity and not result["healthy"]:
            parser.exit(2)
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        parser.exit(1, f'Error: {error}\n')


if __name__ == '__main__':
    main()