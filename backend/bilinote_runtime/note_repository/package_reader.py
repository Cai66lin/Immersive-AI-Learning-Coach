"""严格读取版本化ZIP64清单；不解压任意路径或执行包内对象。"""

import hashlib
import json
import re
import stat
import zipfile

from .contracts import PACKAGE_FORMAT, PACKAGE_FORMATS, PROFILES, RepositoryError, strict_json
from .snapshots import TABLES, TABLES_V1, record_key


class PackageReader:
    def __init__(self, path):
        self.path = path
        self.archive = None
        self.resources = {}

    def __enter__(self):
        try:
            self.archive = zipfile.ZipFile(self.path, "r", allowZip64=True)
            infos = self.archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise RepositoryError("archive_duplicate_entry", 422)
            for info in infos:
                allowed = info.filename in ("manifest.json", "records.jsonl") or re.fullmatch(r"resources/[0-9a-f]{64}", info.filename)
                mode = info.external_attr >> 16
                if not allowed or info.is_dir() or info.flag_bits & 1 or stat.S_ISLNK(mode) or (
                        stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
                    raise RepositoryError("archive_path_denied", 422)
            # 清单只含固定字段和计数，不承载正文或逐资源列表，此为协议大小而非笔记数量上限。
            if self.archive.getinfo("manifest.json").file_size > 65536:
                raise RepositoryError("archive_manifest_invalid", 422)
            self.manifest = strict_json(self.archive.read("manifest.json"))
            if not isinstance(self.manifest, dict) or set(self.manifest) != {
                    "format", "profile", "records", "counts", "source_sequence"}:
                raise RepositoryError("archive_manifest_invalid", 422)
            if self.manifest["format"] not in PACKAGE_FORMATS or self.manifest["profile"] not in PROFILES:
                raise RepositoryError("archive_format_unsupported", 422)
            self.tables = TABLES_V1 if self.manifest["format"] == PACKAGE_FORMAT else TABLES
            if type(self.manifest['source_sequence']) is not int or self.manifest['source_sequence'] < 0:
                raise RepositoryError('archive_manifest_invalid', 422)
            counts = self.manifest["counts"]
            records = self.manifest["records"]
            if not isinstance(counts, dict) or set(counts) != set(self.tables) or any(type(value) is not int or value < 0 for value in counts.values()):
                raise RepositoryError("archive_manifest_invalid", 422)
            if not isinstance(records, dict) or set(records) != {"sha256", "bytes", "rows"} or not re.fullmatch(
                    r"[0-9a-f]{64}", str(records["sha256"])) or any(type(records[key]) is not int or records[key] < 0 for key in ("bytes", "rows")):
                raise RepositoryError("archive_manifest_invalid", 422)
            if self.archive.getinfo("records.jsonl").file_size != records["bytes"] or sum(counts.values()) != records["rows"]:
                raise RepositoryError("archive_integrity", 422)
            return self
        except RepositoryError:
            self.__exit__(None, None, None)
            raise
        except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile):
            self.__exit__(None, None, None)
            raise RepositoryError("archive_invalid", 422) from None

    def __exit__(self, *unused):
        if self.archive is not None:
            self.archive.close()

    def records(self):
        checksum, size, count = hashlib.sha256(), 0, 0
        actual = {family: 0 for family in self.tables}
        seen = set()
        try:
            with self.archive.open("records.jsonl") as source:
                for line in source:
                    checksum.update(line)
                    size += len(line)
                    if size > self.manifest["records"]["bytes"]:
                        raise RepositoryError("archive_integrity", 422)
                    value = strict_json(line)
                    if not isinstance(value, dict) or set(value) != {"family", "record"} or value["family"] not in self.tables or not isinstance(value["record"], dict):
                        raise RepositoryError("archive_record_invalid", 422)
                    family, row = value["family"], value["record"]
                    key = family, record_key(family, row)
                    if key in seen:
                        raise RepositoryError("archive_duplicate_record", 422)
                    seen.add(key)
                    actual[family] += 1
                    count += 1
                    if family == "resources":
                        resource_id = row.get("id")
                        if not isinstance(resource_id, str) or not re.fullmatch(r"[0-9a-f]{64}", resource_id) or row.get("sha256") != resource_id or type(row.get("bytes")) is not int or row["bytes"] < 0 or row.get("state") != "ready":
                            raise RepositoryError("archive_resource_invalid", 422)
                        if self.archive.getinfo("resources/" + resource_id).file_size != row["bytes"]:
                            raise RepositoryError("resource_size_mismatch", 422)
                        self.resources[resource_id] = row
                    yield family, row
            if checksum.hexdigest() != self.manifest["records"]["sha256"] or size != self.manifest["records"]["bytes"] or count != self.manifest["records"]["rows"] or actual != self.manifest["counts"]:
                raise RepositoryError("archive_integrity", 422)
            if set(self.archive.namelist()) != {"manifest.json", "records.jsonl", *("resources/" + value for value in self.resources)}:
                raise RepositoryError("archive_resource_set", 422)
        except RepositoryError:
            raise
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, zipfile.BadZipFile):
            raise RepositoryError("archive_record_invalid", 422) from None

    def verify_resources(self, check=lambda: None):
        for resource_id, row in self.resources.items():
            checksum = hashlib.sha256()
            with self.archive.open("resources/" + resource_id) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    check()
                    checksum.update(chunk)
            if checksum.hexdigest() != row["sha256"]:
                raise RepositoryError("resource_integrity", 422)
