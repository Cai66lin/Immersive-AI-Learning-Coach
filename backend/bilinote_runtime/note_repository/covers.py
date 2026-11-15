"""封面是笔记级受管附件；读取列表不联网，失败只在明确重试时重新获取。"""

import http.client
import io
import ipaddress
import json
import socket
import ssl
import threading
import time
import weakref
from contextlib import closing
from urllib.parse import parse_qsl, urljoin, urlsplit

from .contracts import RepositoryError, identity


MAX_BYTES = 8 * 1024 * 1024
MIMES = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}


def validate_image(data, claimed):
    if not isinstance(data, bytes) or not data or len(data) > MAX_BYTES:
        raise RepositoryError("cover_invalid")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image:
            mime = MIMES.get(image.format)
            if mime is None or mime != claimed or image.width * image.height > 40_000_000:
                raise RepositoryError("cover_invalid")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
        return mime
    except RepositoryError:
        raise
    except Exception:
        raise RepositoryError("cover_invalid") from None


def fetch_cover(url, cancelled=lambda: False):
    """限定公开HTTP地址并固定已核验IP，拒绝认证、代理继承和内网重定向。"""
    deadline = time.monotonic() + 4
    for _ in range(4):
        if cancelled() or time.monotonic() >= deadline:
            raise RepositoryError("cover_stopped")
        try:
            if not isinstance(url, str) or len(url) > 8192:
                raise RepositoryError("cover_source_denied")
            part = urlsplit(url)
            if part.scheme not in ("http", "https") or not part.hostname or part.username or part.password:
                raise RepositoryError("cover_source_denied")
            port = part.port or (443 if part.scheme == "https" else 80)
            if port not in (80, 443) or any(c in url for c in ("\r", "\n", "\x00")):
                raise RepositoryError("cover_source_denied")
            denied = {"token", "apikey", "api_key", "authorization", "cookie", "password", "credential", "signature"}
            if any(key.lower() in denied or key.lower().startswith("x-amz-") for key, _ in parse_qsl(part.query)):
                raise RepositoryError("cover_source_denied")
            addresses = socket.getaddrinfo(part.hostname, port, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
                raise RepositoryError("cover_source_denied")
            family, socktype, protocol, _, address = addresses[0]
            connection = http.client.HTTPConnection(part.hostname, port, timeout=max(.01, deadline - time.monotonic()))
            watchdog = None
            def connect():
                nonlocal watchdog
                if cancelled() or time.monotonic() >= deadline:
                    raise RepositoryError("cover_stopped")
                stream = socket.socket(family, socktype, protocol)
                try:
                    stream.settimeout(max(.01, deadline - time.monotonic()))
                    stream.connect(address)
                    if part.scheme == "https":
                        stream = ssl.create_default_context().wrap_socket(stream, server_hostname=part.hostname)
                    connection.sock = stream
                    def stop_read():
                        try: stream.shutdown(socket.SHUT_RDWR)
                        except OSError: pass
                    watchdog = threading.Timer(max(.01, deadline - time.monotonic()), stop_read)
                    watchdog.daemon = True
                    watchdog.start()
                except BaseException:
                    stream.close()
                    raise
            connection.connect = connect
            response = None
            try:
                connection.request("GET", (part.path or "/") + ("?" + part.query if part.query else ""),
                                   headers={"Accept": ", ".join(MIMES.values()), "Accept-Encoding": "identity"})
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    target = response.getheader("Location")
                    if not target:
                        raise RepositoryError("cover_unavailable")
                    url = urljoin(url, target)
                    continue
                mime = (response.getheader("Content-Type") or "").split(";", 1)[0].lower()
                if response.status != 200 or mime not in MIMES.values() or response.getheader("Content-Encoding", "identity") != "identity":
                    raise RepositoryError("cover_unavailable")
                size = response.getheader("Content-Length")
                if size and (not size.isdecimal() or int(size) > MAX_BYTES):
                    raise RepositoryError("cover_invalid")
                chunks, received = [], 0
                while True:
                    if cancelled() or time.monotonic() >= deadline:
                        raise RepositoryError("cover_stopped")
                    if connection.sock:
                        connection.sock.settimeout(max(.01, deadline - time.monotonic()))
                    chunk = response.read1(min(64 * 1024, MAX_BYTES + 1 - received))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    received += len(chunk)
                    if received > MAX_BYTES:
                        raise RepositoryError("cover_invalid")
                data = b"".join(chunks)
                if cancelled() or time.monotonic() >= deadline:
                    raise RepositoryError("cover_stopped")
                if size and len(data) != int(size):
                    raise RepositoryError("cover_invalid")
                validate_image(data, mime)
                return data, mime
            finally:
                if watchdog is not None:
                    watchdog.cancel()
                if response is not None:
                    response.close()
                connection.close()
        except RepositoryError:
            raise
        except Exception:
            raise RepositoryError("cover_unavailable") from None
    raise RepositoryError("cover_source_denied")


class Covers:
    def __init__(self, repository):
        self.repository = repository
        self.guard = threading.RLock()
        self.locks = weakref.WeakValueDictionary()
        self.fetch_slots = threading.BoundedSemaphore(3)

    def recover_interrupted(self, note_ids):
        """独占资源恢复后只标记未提交封面；重开不重新请求上游或发布未提交字节。"""
        with self.repository.database.transaction() as connection:
            for note_id in set(note_ids):
                if not connection.execute('SELECT 1 FROM note_records WHERE id=?', (note_id,)).fetchone():
                    continue
                if connection.execute("SELECT 1 FROM note_resource_refs WHERE owner_kind='note' AND owner_id=? AND purpose='cover'", (note_id,)).fetchone():
                    continue
                connection.execute("INSERT INTO repository_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                   ('cover-failure:' + note_id, 'cover_unavailable'))
                connection.execute('UPDATE note_records SET sequence=? WHERE id=?', (self.repository.database.changed(connection), note_id))

    def obtain(self, note_id, url, fetch, cancelled):
        while not self.fetch_slots.acquire(timeout=.05):
            if cancelled():
                raise RepositoryError("cover_stopped")
        try:
            if cancelled():
                raise RepositoryError("cover_stopped")
            data, mime = (fetch or fetch_cover)(url, cancelled)
            validate_image(data, mime)
            if cancelled():
                raise RepositoryError("cover_stopped")
            return self.repository.resources.put(io.BytesIO(data), mime=mime, owner=("note", note_id))
        finally:
            self.fetch_slots.release()

    def source(self, connection, note_id):
        note = self.repository._note(connection, note_id, include_trash=True)
        head = connection.execute("SELECT payload FROM note_revisions WHERE id=?", (note["head"],)).fetchone()
        audio = json.loads(head[0]).get("audio_meta", {}) if head else {}
        if not audio.get("cover_url"):
            from .provenance import Provenance
            origin = Provenance(self.repository).view(connection, note_id, details=True)
            audio = (origin or {}).get("details", {}).get("audio_meta", {})
        return {key: audio[key] for key in ("title", "cover_url", "duration", "platform", "video_id") if key in audio}

    def view(self, connection, note_id):
        ref = connection.execute("SELECT resource_id FROM note_resource_refs WHERE owner_kind='note' AND owner_id=? AND purpose='cover' ORDER BY resource_id", (note_id,)).fetchone()
        if ref:
            record, _ = self.repository.resources.require(connection, ref[0], verify=False)
            return {"state": "available", "resource_id": record["id"]}
        row = connection.execute("SELECT value FROM repository_meta WHERE key=?", ("cover-failure:" + identity(note_id),)).fetchone()
        if row:
            return {"state": "failed", "reason": row[0]}
        return {"state": "uncached" if self.source(connection, note_id).get("cover_url") else "none"}

    def cache(self, note_id, *, retry=False, fetch=None, cancelled=lambda: False):
        note_id = identity(note_id)
        with self.guard:
            lock = self.locks.setdefault(note_id, threading.Lock())
        with lock, self.repository.activities.operation(note_id):
            with closing(self.repository.database.connect()) as connection:
                self.repository._writable(connection, note_id)
                current = self.view(connection, note_id)
                if current["state"] == "available":
                    self.repository.resources.require(connection, current["resource_id"])
                    return current
                if current["state"] == "none" or (current["state"] == "failed" and not retry):
                    return current
                url = self.source(connection, note_id).get("cover_url")
            if cancelled():
                raise RepositoryError("cover_stopped")
            try:
                resource = self.obtain(note_id, url, fetch, cancelled)
            except RepositoryError as error:
                if error.code == "cover_stopped":
                    raise
                if error.code not in ("cover_source_denied", "cover_unavailable", "cover_invalid"):
                    raise
                with self.repository.database.transaction() as connection:
                    self.repository._writable(connection, note_id)
                    connection.execute("INSERT INTO repository_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                       ("cover-failure:" + note_id, error.code))
                    connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (self.repository.database.changed(connection), note_id))
                return {"state": "failed", "reason": error.code}
            return {"state": "available", "resource_id": resource["id"]}
