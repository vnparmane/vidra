import json
import re
import shutil
import sqlite3
from uuid import uuid4

from ..common import MAX_UPLOAD_BYTES, file_digest, now, relative_path
from ..domain.errors import IntegrityFailure
from .analysis_artifacts import AnalysisArtifacts


class MaintenanceService:
    def __init__(self, database, storage):
        self.database = database
        self.storage = storage
        self.artifacts = AnalysisArtifacts(database.root)

    def referenced_artifacts(self, connection):
        rows = connection.execute("SELECT result FROM analysis_runs WHERE state='complete'")
        return [asset for row in rows for asset in json.loads(row["result"])["artifacts"]]

    def reconcile(self):
        with self.database.lock, self.database.connect() as connection:
            scenes = [json.loads(row["document"]) for row in connection.execute("SELECT document FROM scenes")]
            expected = {scene["storage_uri"] for scene in scenes}
            missing, corrupt, unchecked = [], [], []
            for scene in scenes:
                uri = scene["storage_uri"]
                path = self.storage.path(uri)
                if not path.exists():
                    missing.append(uri)
                    continue
                try:
                    self.storage.read(uri, scene.get("storage_checksum"))
                except IntegrityFailure:
                    corrupt.append(uri)
                if not scene.get("storage_checksum"):
                    unchecked.append(uri)
            actual = {path.relative_to(self.database.root).as_posix() for path in (self.database.root / "rasters").glob("*.npz")}
            assets = self.referenced_artifacts(connection)
            for asset in assets:
                uri = asset["storage_uri"]
                expected.add(uri)
                if not self.artifacts.path(uri).exists():
                    missing.append(uri)
                else:
                    try:
                        self.artifacts.read(asset)
                    except IntegrityFailure:
                        corrupt.append(uri)
            actual.update(path.relative_to(self.database.root).as_posix() for path in (self.database.root / "analysis_artifacts").glob("*.npz"))
            return {"healthy": not missing and not corrupt, "missing": missing, "corrupt": corrupt,
                    "orphans": sorted(actual - expected), "legacy_without_checksum": unchecked,
                    "checked_scenes": len(scenes), "checked_artifact_references": len(assets), "mutated": False}

    def backup(self, destination):
        destination = relative_path(destination)
        if destination.exists() or destination.is_relative_to(self.database.root):
            raise ValueError("Backup destination must be new and outside the active data directory")
        staging = destination.with_name(destination.name + ".partial-" + uuid4().hex)
        staging.mkdir(parents=True)
        try:
            with self.database.lock, self.database.connect() as connection:
                scenes = [json.loads(row["document"]) for row in connection.execute("SELECT document FROM scenes")]
                target = sqlite3.connect(staging / "catalog.sqlite3")
                try:
                    connection.backup(target)
                finally:
                    target.close()
                for scene in scenes:
                    self.storage.read(scene["storage_uri"], scene.get("storage_checksum"))
                    path = staging / scene["storage_uri"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(self.storage.path(scene["storage_uri"]), path)
                for asset in self.referenced_artifacts(connection):
                    self.artifacts.read(asset)
                    path = staging / asset["storage_uri"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(self.artifacts.path(asset["storage_uri"]), path)
                files = {path.relative_to(staging).as_posix(): file_digest(path)
                         for path in staging.rglob("*") if path.is_file()}
                manifest = {"format": "earthwatch-backup-v1", "created_at": now(), "scenes": len(scenes),
                            "files": files, "note": "Catalog, referenced rasters and completed analysis artifacts; inbox, archives and orphan artifacts excluded"}
                (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            staging.replace(destination)
        except Exception:
            shutil.rmtree(staging)
            raise
        return {"destination": str(destination), "scenes": len(scenes), "files": len(files)}

    @staticmethod
    def restore(source, destination):
        source, destination = relative_path(source), relative_path(destination)
        if destination.exists():
            raise ValueError("Restore destination must not already exist")
        manifest_path = relative_path(source / "manifest.json")
        if manifest_path.stat().st_size > MAX_UPLOAD_BYTES:
            raise IntegrityFailure("Backup manifest exceeds size limit")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format") != "earthwatch-backup-v1" or not isinstance(manifest.get("files"), dict) or "catalog.sqlite3" not in manifest["files"]:
            raise IntegrityFailure("Unsupported or incomplete backup manifest")
        if not isinstance(manifest.get("files"), dict) or len(manifest["files"]) > 20001:
            raise IntegrityFailure("Invalid backup file inventory")
        validated = []
        for uri, checksum in manifest["files"].items():
            path = relative_path(uri)
            if (uri != "catalog.sqlite3" and not re.fullmatch(r"(?:rasters|analysis_artifacts)/[a-f0-9]{64}\.npz", uri)) or not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
                raise IntegrityFailure("Unsafe backup entry")
            input_path = relative_path(source / path)
            if file_digest(input_path) != checksum:
                raise IntegrityFailure("Backup checksum mismatch")
            validated.append((path, checksum))
        staging = destination.with_name(destination.name + ".partial-" + uuid4().hex)
        staging.mkdir(parents=True)
        try:
            for path, checksum in validated:
                target = staging / path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / path, target)
                if file_digest(target) != checksum:
                    raise IntegrityFailure("Backup changed during restore")
            connection = sqlite3.connect(staging / "catalog.sqlite3")
            try:
                if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise IntegrityFailure("Backup catalog integrity check failed")
                with connection:
                    connection.execute("""UPDATE queue SET state='queued',lease_until=NULL,lease_token=NULL,
                        available_at=0 WHERE state='running'""")
            finally:
                connection.close()
            from ..repositories.database import Database
            from .local import LocalRasterStorage
            restored = Database(staging)
            with restored.connect(write=True) as connection:
                running = list(connection.execute("SELECT tenant_id,run_id FROM analysis_runs WHERE state='running'"))
                for run in running:
                    sequence = connection.execute("SELECT coalesce(max(sequence),0)+1 FROM analysis_run_events WHERE tenant_id=? AND run_id=?",
                                                  (run["tenant_id"], run["run_id"])).fetchone()[0]
                    document = {"sequence": sequence, "action": "restore_requeued", "actor": "restore", "recorded_at": now()}
                    connection.execute("INSERT INTO analysis_run_events(tenant_id,run_id,sequence,document) VALUES (?,?,?,?)",
                                       (run["tenant_id"], run["run_id"], sequence, json.dumps(document)))
                connection.execute("UPDATE analysis_runs SET state='queued',attempts=0,lease_until=NULL,lease_token=NULL,available_at=0 WHERE state='running'")
            report = MaintenanceService(restored, LocalRasterStorage(staging)).reconcile()
            if not report["healthy"]:
                raise IntegrityFailure("Backup does not contain all intact referenced rasters")
            staging.replace(destination)
        except Exception:
            shutil.rmtree(staging)
            raise
        return {"destination": str(destination), "files": len(validated)}