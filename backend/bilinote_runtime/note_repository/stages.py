"""阶段值与必要资源统一提交；受管副本恢复，不读取旧断点或猜测外部路径。"""

import json
import base64
import binascii
import io
import mimetypes
import os
import re
import shutil
from contextlib import closing
from pathlib import Path

from .contracts import RepositoryError, digest, identity, public_metadata
from .paths import safe_path, sync_directory


class StageLedger:
    def __init__(self, binding):
        self.binding = binding
        self.repository = binding.repository
        self.run_id = binding.run_id

    def _record(self, stage):
        with closing(self.repository.database.connect()) as connection:
            row = connection.execute("SELECT * FROM note_stages WHERE run_id=? AND stage=?", (self.run_id, identity(stage))).fetchone()
            if row is None:
                return None
            value = json.loads(row["payload"])
            if row["digest"] != digest(value):
                raise RepositoryError("stage_integrity")
            return value

    def _materialize(self, resource_id, extension):
        if not re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", extension):
            raise RepositoryError("invalid_stage_artifact")
        with closing(self.repository.database.connect()) as connection:
            resource, source = self.repository.resources.require(connection, resource_id)
        target = safe_path(self.binding.workspace, "restored", resource_id + extension)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            self.repository.resources.verify_path(target, resource["sha256"], resource["bytes"])
            return str(target)
        if self.repository.resources.free_bytes() < 2 * 1024 ** 3 + resource["bytes"]:
            raise RepositoryError("disk_space", 507)
        temporary = safe_path(target.parent, resource_id + ".part")
        if temporary.exists():
            temporary.unlink()
        try:
            with source.open("rb") as incoming, temporary.open("xb") as outgoing:
                shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
                outgoing.flush()
                os.fsync(outgoing.fileno())
            self.repository.resources.verify_path(temporary, resource["sha256"], resource["bytes"])
            temporary.replace(target)
            sync_directory(target.parent)
        finally:
            if temporary.exists():
                temporary.unlink()
        return str(target)

    def _decode(self, value):
        if not isinstance(value, dict):
            return value
        if set(value) == {"$map"}:
            return {key: self._decode(item) for key, item in value["$map"].items()}
        if set(value) == {"$list"}:
            return [self._decode(item) for item in value["$list"]]
        if set(value) == {"$resource", "extension"}:
            return self._materialize(value["$resource"], value["extension"])
        if set(value) == {"$data_resource", "mime"}:
            with closing(self.repository.database.connect()) as connection:
                _, path = self.repository.resources.require(connection, value["$data_resource"])
            return "data:" + value["mime"] + ";base64," + base64.b64encode(path.read_bytes()).decode("ascii")
        raise RepositoryError("invalid_stage_artifact")

    def _encode(self, value, paths, resources):
        if isinstance(value, dict):
            return {"$map": {key: self._encode(item, paths, resources) for key, item in value.items()}}
        if isinstance(value, (tuple, list)):
            return {"$list": [self._encode(item, paths, resources) for item in value]}
        if isinstance(value, Path):
            value = str(value)
        if isinstance(value, str) and value in paths:
            return paths[value]
        if isinstance(value, str) and value.startswith("data:image/"):
            matched = re.fullmatch(r"data:(image/(?:jpeg|png|gif|webp));base64,([A-Za-z0-9+/=\r\n]+)", value)
            if not matched:
                raise RepositoryError("invalid_stage_image")
            try:
                data = base64.b64decode(matched[2].replace("\r", "").replace("\n", ""), validate=True)
            except (ValueError, binascii.Error):
                raise RepositoryError("invalid_stage_image") from None
            resource = self.repository.resources.put(io.BytesIO(data), mime=matched[1], owner=("run", self.run_id))
            resources.append(resource)
            return {"$data_resource": resource["id"], "mime": matched[1]}
        return value

    def run(self, stage, callback, artifacts=None):
        stage = identity(stage)
        saved = self._record(stage)
        if saved is not None:
            for artifact in saved["artifacts"]:
                self._materialize(artifact["resource_id"], artifact["extension"])
            return self._decode(saved["value"])
        value = callback()
        resources, records, paths = [], [], {}
        for item in artifacts() if artifacts else ():
            path, until = item if isinstance(item, tuple) else (item, None)
            if not path:
                continue
            # 输入可为用户明确选择的原片，只读它；恢复及附属输出始终位于本运行目录。
            source = Path(path).absolute()
            safe_path(source.parent, source.name)
            if not source.is_file():
                raise RepositoryError("resource_missing")
            with source.open("rb") as stream:
                prepared = self.repository.resources.put(stream, mime=mimetypes.guess_type(source.name)[0] or "application/octet-stream",
                                                         owner=("run", self.run_id))
            extension = source.suffix if re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", source.suffix) else ".bin"
            reference = {"$resource": prepared["id"], "extension": extension}
            paths[str(path)] = paths[str(source)] = reference
            resources.append(prepared)
            records.append({"resource_id": prepared["id"], "extension": extension, "until": until, "name": source.name})
        payload = {"value": self._encode(public_metadata(value), paths, resources), "artifacts": records}
        self.repository.save_stage(self.run_id, stage, payload, resources=resources)
        return value

    def read(self, stage):
        saved = self._record(identity(stage))
        if saved is None:
            raise RepositoryError("stage_unavailable")
        for artifact in saved.get("artifacts", []):
            self._materialize(artifact["resource_id"], artifact["extension"])
        return self._decode(saved["value"])
