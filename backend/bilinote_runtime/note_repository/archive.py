"""ZIP64资料输出及受管操作文件；不使用巨型图片base64快照。"""

import hashlib
import json
import os
import zipfile
from contextlib import closing

from .contracts import PACKAGE_FORMAT, RepositoryError, canonical, identity, storage_key
from .operations import Operations
from .package_reader import PackageReader
from .paths import safe_path, sync_directory
from .snapshots import Snapshots


def file_digest(path):
    checksum = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(chunk)
            size += len(chunk)
    return checksum.hexdigest(), size


def operation_path(repository, operation_id, name):
    if name not in ("input.zip", "input.part", "records.jsonl", "build.zip", "result.zip"):
        raise RepositoryError("path_denied", 422)
    return safe_path(repository.root, "operations", storage_key(operation_id), name)


def zip64_entry(archive, name):
    """同时声明本地头和中央目录的ZIP64版本，兼容现有Python运行时。"""
    info = zipfile.ZipInfo(name)
    info.extract_version = 45
    info.create_version = 45
    info.compress_type = zipfile.ZIP_STORED
    return archive.open(info, "w", force_zip64=True)


class Archives:
    def __init__(self, repository):
        self.repository = repository
        self.operations = Operations(repository)
        self.snapshots = Snapshots(repository)
        self.readers = {}

    def export(self, *, note_ids=None, profile="complete", operation_id=None):
        operation = self.snapshots.capture(note_ids=note_ids, profile=profile, operation_id=operation_id)
        if operation["state"] == "completed":
            return operation
        return self.build(operation["id"])

    def build(self, operation_id):
        if self.operations.get(operation_id)["kind"] != "export":
            raise RepositoryError("invalid_operation", 422)
        operation = self.operations.claim(operation_id, "packaging")
        if operation["state"] == "completed":
            return operation
        records = operation_path(self.repository, operation_id, "records.jsonl")
        output = operation_path(self.repository, operation_id, "build.zip")
        target = operation_path(self.repository, operation_id, "result.zip")
        records.parent.mkdir(parents=True, exist_ok=True)
        try:
            # 仅清理本操作前次未发布构包文件，不触碰已完成资料包或用户原文件。
            for temporary in (records, output):
                if temporary.exists():
                    temporary.unlink()
            records_hash = hashlib.sha256()
            records_size = count = 0
            with closing(self.repository.database.connect()) as connection, records.open("xb") as stream:
                for row in connection.execute("SELECT family,payload FROM note_snapshot_rows WHERE operation_id=? ORDER BY family,record_key", (operation_id,)):
                    self.operations.check(operation_id)
                    encoded = (canonical({"family": row["family"], "record": json.loads(row["payload"])}) + "\n").encode("utf-8")
                    stream.write(encoded)
                    records_hash.update(encoded)
                    records_size += len(encoded)
                    count += 1
                stream.flush()
                os.fsync(stream.fileno())
            manifest = {"format": operation["progress"].get("package_format", PACKAGE_FORMAT), "profile": operation["request"]["profile"],
                        "records": {"sha256": records_hash.hexdigest(), "bytes": records_size, "rows": count},
                        "counts": operation["progress"]["counts"],
                        "source_sequence": operation["progress"]["source_sequence"]}
            if target.exists():
                # 文件已就位但收据未提交的中断，只在逐项验证匹配原快照后补齐收据。
                with PackageReader(target) as recovered:
                    for _ in recovered.records():
                        self.operations.check(operation_id)
                    if recovered.manifest != manifest:
                        raise RepositoryError("artifact_conflict")
                    recovered.verify_resources(lambda: self.operations.check(operation_id))
                sha, size = file_digest(target)
                with self.repository.database.transaction() as connection:
                    self.operations.check(operation_id)
                    finished = self.operations.finish(connection, operation_id, {"artifact": "result.zip", "sha256": sha,
                        "bytes": size, "profile": manifest["profile"], "counts": manifest["counts"]})
                    self.operations.release(connection, operation_id)
                records.unlink()
                return finished
            if self.repository.resources.free_bytes() < 2 * 1024 ** 3 + records_size:
                raise RepositoryError("disk_space", 507)
            with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                archive.writestr("manifest.json", canonical(manifest).encode("utf-8"))
                with records.open("rb") as source, zip64_entry(archive, "records.jsonl") as destination:
                    self._copy(operation_id, source, destination)
                with closing(self.repository.database.connect()) as connection:
                    rows = connection.execute("SELECT payload FROM note_snapshot_rows WHERE operation_id=? AND family='resources' ORDER BY record_key", (operation_id,))
                    completed = 0
                    for row in rows:
                        self.operations.check(operation_id)
                        resource = json.loads(row[0])
                        path = safe_path(self.repository.root, "objects", resource["sha256"][:2], resource["sha256"])
                        self.repository.resources.verify_path(path, resource["sha256"], resource["bytes"])
                        with path.open("rb") as source, zip64_entry(archive, "resources/" + resource["id"]) as destination:
                            self._copy(operation_id, source, destination)
                        completed += 1
                        self.operations.update(operation_id, progress={**operation["progress"], "resources_done": completed})
            with output.open("r+b") as stream:
                stream.flush()
                os.fsync(stream.fileno())
            sha, size = file_digest(output)
            self.operations.check(operation_id)
            if target.exists():
                raise RepositoryError("artifact_conflict")
            output.replace(target)
            sync_directory(target.parent)
            self.repository.fault("export_file_installed")
            with self.repository.database.transaction() as connection:
                current = self.operations.get(operation_id, connection)
                if current["state"] == "cancelling":
                    from .operations import OperationCancelled
                    raise OperationCancelled()
                result = {"artifact": "result.zip", "sha256": sha, "bytes": size,
                          "profile": manifest["profile"], "counts": manifest["counts"]}
                finished = self.operations.finish(connection, operation_id, result)
                self.operations.release(connection, operation_id)
                self.repository.fault("export_before_commit")
            if records.exists():
                records.unlink()
            return finished
        except BaseException as error:
            self.operations.stopped(operation_id, error)
            raise

    def _copy(self, operation_id, source, destination):
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            self.operations.check(operation_id)
            if self.repository.resources.free_bytes() < 2 * 1024 ** 3 + len(chunk):
                raise RepositoryError("disk_space", 507)
            destination.write(chunk)

    def artifact(self, operation_id):
        operation = self.operations.get(operation_id)
        if operation["state"] != "completed" or operation["kind"] != "export":
            raise RepositoryError("artifact_not_ready")
        path = operation_path(self.repository, operation_id, "result.zip")
        if not path.exists():
            raise RepositoryError("artifact_cleaned", 410)
        sha, size = file_digest(path)
        if sha != operation["result"]["sha256"] or size != operation["result"]["bytes"]:
            raise RepositoryError("resource_integrity")
        return path

    def cleanup(self, operation_id):
        with self.repository.database.write_lock:
            if self.readers.get(operation_id):
                raise RepositoryError("artifact_in_use")
            return self._cleanup(operation_id)

    def trim_intermediates(self):
        """只收尾已确定操作的冗余中间件；已发布导出成品必须明确清理。"""
        removed, unconfirmed = 0, []
        with self.repository.database.write_lock:
            for operation in self.operations.list():
                if operation['state'] not in ('completed', 'cancelled'):
                    continue
                names = ['input.part', 'records.jsonl', 'build.zip']
                if operation['kind'] == 'import':
                    names.append('input.zip')
                if operation['state'] == 'cancelled':
                    names.append('result.zip')
                try:
                    paths = [operation_path(self.repository, operation['id'], name) for name in names]
                    for path in paths:
                        if path.exists() and (not path.is_file() or path.stat().st_nlink > 1):
                            raise RepositoryError('path_denied')
                    for path in paths:
                        if path.exists():
                            size = path.stat().st_size
                            path.unlink()
                            removed += size
                    with self.repository.database.transaction() as connection:
                        self.operations.release(connection, operation['id'])
                except RepositoryError as error:
                    unconfirmed.append({'id': operation['id'], 'error': error.code})
                except OSError:
                    unconfirmed.append({'id': operation['id'], 'error': 'cleanup_not_confirmed'})
        return {'temporary_file_bytes_deleted': removed, 'unconfirmed': unconfirmed}

    def pin_read(self, operation_id):
        with self.repository.database.write_lock:
            if self.repository.database.sealed:
                raise RepositoryError("repository_closing")
            path = self.artifact(operation_id)
            self.readers[operation_id] = self.readers.get(operation_id, 0) + 1
            return path

    def release_read(self, operation_id):
        with self.repository.database.write_lock:
            count = self.readers.get(operation_id, 0)
            if count > 1:
                self.readers[operation_id] = count - 1
            else:
                self.readers.pop(operation_id, None)

    def _cleanup(self, operation_id):
        operation = self.operations.get(operation_id)
        if operation["state"] not in ("completed", "cancelled"):
            raise RepositoryError("operation_not_settled")
        removed = 0
        for name in ("input.zip", "input.part", "records.jsonl", "build.zip", "result.zip"):
            path = operation_path(self.repository, operation_id, name)
            if path.exists():
                if not path.is_file():
                    raise RepositoryError("path_denied")
                size = path.stat().st_size
                path.unlink()
                removed += size
        with self.repository.database.transaction() as connection:
            self.operations.release(connection, operation_id)
            current = self.operations.get(operation_id, connection)
            connection.execute("UPDATE note_operations SET progress=?,updated=? WHERE id=?",
                               (canonical({**current["progress"], "artifact_cleaned": True}), self.repository.clock(), operation_id))
        return {"operation_id": operation_id, "removed_bytes": removed, "receipt_retained": True}
