"""本地输入以受管资源交接，客户端不提供物理路径，未发起生成的输入可明确丢弃。"""

import re
from contextlib import closing
from pathlib import PureWindowsPath

from .contracts import RepositoryError, identity


class Uploads:
    def __init__(self, repository):
        self.repository = repository
        self.active = set()

    def create(self, stream, filename, mime="application/octet-stream"):
        label = PureWindowsPath(str(filename or "media")).name
        extension = PureWindowsPath(label).suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,12}", extension):
            extension = ".bin"
        if not isinstance(mime, str) or not re.fullmatch(r"[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+", mime):
            mime = "application/octet-stream"
        upload_id = identity()
        with self.repository.database.transaction() as connection:
            connection.execute("INSERT INTO note_uploads VALUES(?,'working',NULL,?,?,?)", (upload_id, extension, label, self.repository.clock()))
            self.active.add(upload_id)
        try:
            resource = self.repository.resources.put(stream, mime=mime, owner=("upload", upload_id))
            if resource["bytes"] == 0:
                raise RepositoryError("upload_empty", 422)
            with self.repository.database.transaction() as connection:
                connection.execute("UPDATE note_uploads SET state='ready',resource_id=? WHERE id=?", (resource["id"], upload_id))
            return {"url": "note-upload:" + upload_id, "upload_id": upload_id, "saved": True}
        except BaseException:
            with self.repository.database.transaction() as connection:
                connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='upload' AND owner_id=?", (upload_id,))
                connection.execute("DELETE FROM note_uploads WHERE id=?", (upload_id,))
            raise
        finally:
            self.active.discard(upload_id)

    def discard(self, upload_id):
        with self.repository.database.transaction() as connection:
            row = connection.execute("SELECT state FROM note_uploads WHERE id=?", (identity(upload_id),)).fetchone()
            if row is None:
                return {"saved": True}
            if row[0] != "ready" or upload_id in self.active:
                raise RepositoryError("upload_in_use")
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='upload' AND owner_id=?", (upload_id,))
            connection.execute("DELETE FROM note_uploads WHERE id=?", (upload_id,))
            return {"saved": True}

    def list(self):
        with closing(self.repository.database.connect()) as connection:
            return {"uploads": [dict(row) for row in connection.execute(
                "SELECT u.id,u.label,u.created,r.bytes FROM note_uploads u JOIN note_resources r ON u.resource_id=r.id WHERE u.state='ready' ORDER BY u.created,u.id")]}

    def claim(self, upload_id, run_id, connection):
        row = connection.execute("SELECT * FROM note_uploads WHERE id=?", (identity(upload_id),)).fetchone()
        if row is None or row["state"] not in ("ready", "claimed"):
            raise RepositoryError("upload_unavailable")
        self.repository.resources.reference(connection, "run", run_id, [row["resource_id"]])
        self.repository.save_stage(run_id, "source_upload", {"upload_id": upload_id, "label": row["label"],
            "artifacts": [{"resource_id": row["resource_id"], "extension": row["extension"], "until": "postprocess", "name": row["label"]}]}, connection=connection)
        connection.execute("UPDATE note_uploads SET state='claimed' WHERE id=?", (upload_id,))
        connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='upload' AND owner_id=?", (upload_id,))

    @staticmethod
    def resolve(binding, source):
        if not source.startswith("note-upload:"):
            raise RepositoryError("upload_unavailable")
        upload_id = identity(source.removeprefix("note-upload:"))
        stage = next((row for row in binding.repository.stages(binding.run_id) if row["stage"] == "source_upload"), None)
        if stage is None or stage["payload"].get("upload_id") != upload_id:
            raise RepositoryError("upload_identity_changed")
        artifact = stage["payload"]["artifacts"][0]
        from .stages import StageLedger
        return StageLedger(binding)._materialize(artifact["resource_id"], artifact["extension"])

    def recover(self):
        # 仅在实例独占锁取得后调用，未完成上传不能伪装成可复用输入。
        with self.repository.database.transaction() as connection:
            rows = connection.execute("SELECT id FROM note_uploads WHERE state='working'").fetchall()
            for row in rows:
                connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='upload' AND owner_id=?", (row[0],))
                connection.execute("DELETE FROM note_uploads WHERE id=?", (row[0],))
