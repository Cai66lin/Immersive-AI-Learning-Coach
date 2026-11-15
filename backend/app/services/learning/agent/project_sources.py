"""只读取显式选定且登记于项目清单的笔记快照。"""

import hashlib
import json
from pathlib import Path

from bilinote_runtime.profile import checked_path, backend_url
from .contracts import AgentError
from .sources import Catalogue


class ProjectCatalogue(Catalogue):
    def __init__(self, root: Path):
        self.project_root = root
        self.root = checked_path(root, '.')
        self.paths = {}

    def _project_items(self):
        try:
            manifest = checked_path(self.project_root, 'project.json')
            if not manifest.exists():
                return {}
            value = json.loads(manifest.read_text(encoding='utf-8'))
            if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('items'), dict):
                raise ValueError()
            return value['items']
        except Exception:
            raise AgentError('source_denied') from None

    def catalogue(self):
        items = self._project_items()
        if set(items).intersection(self.paths):
            raise AgentError('source_denied')
        return [self._describe(identifier) for identifier in items]

    def snapshot(self, identifiers):
        items = self._project_items()
        if not identifiers or any(identifier not in items for identifier in identifiers):
            raise AgentError('history_source_required')
        return super().snapshot(identifiers)

    def _project_path(self, item):
        path = checked_path(self.project_root, item['file'])
        if not path.is_relative_to(self.project_root / 'project') or path.suffix != '.md':
            raise AgentError('source_denied')
        return path

    def _describe(self, identifier):
        try:
            item = self._project_items()[identifier]
            raw = self._project_path(item).read_bytes()
            raw.decode('utf-8', errors='strict')
            if self._revision(item, raw) != item['revision']:
                raise ValueError()
            return {'id': identifier, 'title': item['title'], 'revision': item['revision']}
        except Exception:
            raise AgentError('source_denied') from None

    def _revision(self, item, raw):
        content_hash = hashlib.sha256(raw).hexdigest()
        metadata = item.get('note_metadata')
        if metadata is None:
            return content_hash
        from bilinote_runtime.note_repository.frozen_metadata import source_revision, validate_metadata
        from bilinote_runtime.note_repository.paths import safe_path
        from bilinote_runtime.note_repository.resources import Resources
        validate_metadata(metadata, raw.decode('utf-8', errors='strict'))
        if metadata['version'] != item['version']:
            raise ValueError()
        for resource in metadata['resources']:
            path = safe_path(self.project_root.parent, 'note-repository', 'objects', resource['id'][:2], resource['id'])
            Resources.verify_path(path, resource['sha256'], resource['bytes'])
        return source_revision(content_hash, metadata)

    def read(self, source):
        if self._describe(source['id']) != source:
            raise AgentError('source_changed')
        try:
            item = self._project_items()[source['id']]
            raw = self._project_path(item).read_bytes()
            if self._revision(item, raw) != source['revision']:
                raise ValueError()
            return raw.decode('utf-8')
        except Exception:
            raise AgentError('source_changed') from None

    def summary_resources(self, sources):
        images, conflicts = {}, set()
        for source in sources:
            self.read(source)
            item = self._project_items()[source['id']]
            for row in item.get('note_metadata', {}).get('resource_maps', []):
                if row['state'] != 'ready':
                    continue
                if row['original'] in images and images[row['original']] != row['resource_id']:
                    conflicts.add(row['original'])
                images[row['original']] = row['resource_id']
        return {key: value for key, value in images.items() if key not in conflicts}

    def repository_sources(self, sources):
        result = {}
        for source in sources:
            self.read(source)
            item = self._project_items()[source['id']]
            result[source['id']] = {'note_id': item['task_id'], 'revision_id': item['version']}
        return result

    @staticmethod
    def _knowledge_get(path):
        import httpx
        try:
            with httpx.Client(base_url=backend_url(), trust_env=False,
                              transport=httpx.HTTPTransport(retries=0), timeout=15) as client:
                response = client.get('/api/note-repository' + path)
                response.raise_for_status()
                return response.json()
        except Exception:
            raise AgentError('knowledge_repository_unavailable') from None

    def knowledge_notes(self, course_id):
        from urllib.parse import quote
        return self._knowledge_get('/knowledge/courses/' + quote(course_id, safe=''))['items']

    def knowledge_note(self, note_id):
        from urllib.parse import quote
        from bilinote_runtime.note_repository.contracts import identity
        value = self._knowledge_get('/notes/' + quote(identity(note_id), safe=''))
        revision = next((row for row in value['revisions'] if row['id'] == value['head']), None)
        metadata = revision['payload']['source'].get('knowledge') if revision else None
        if not metadata or metadata.get('confirmed') is not True:
            raise AgentError('knowledge_reference_changed')
        return {'note_id': note_id, 'revision_id': revision['id'], 'markdown': revision['payload']['markdown'], **metadata}

    def knowledge_receipt(self, course_id, operation_id):
        from urllib.parse import quote
        from bilinote_runtime.note_repository.contracts import identity
        return self._knowledge_get('/knowledge/courses/' + quote(course_id, safe='') +
            '/receipts/' + quote(identity(operation_id), safe=''))['receipt']

    def media_source(self, source):
        if self._describe(source['id']) != source:
            raise AgentError('source_denied')
        item = self._project_items()[source['id']]
        metadata = item.get('note_metadata', {}).get('source', {})
        url = metadata.get('url') or metadata.get('video_url')
        platform = metadata.get('platform')
        if not isinstance(url, str) or not isinstance(platform, str):
            raise AgentError('source_media_missing')
        return {'id': source['id'], 'revision': source['revision'], 'url': url, 'platform': platform,
                **{key: metadata[key] for key in ('transcript_ref', 'media_ref') if key in metadata}}
