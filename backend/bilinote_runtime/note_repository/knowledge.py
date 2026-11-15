"""课程知识文档进入统一笔记仓库；跨文档更新只有一个提交点。"""

from contextlib import closing
from copy import deepcopy
import json
import io
import re

from .contracts import RepositoryError, canonical, digest, identity, internal_identity, revision_payload
from .knowledge_markdown import structure, image_targets, replace_images, markdown_targets, note_link, maintain_structure, sync_references


class KnowledgeNotes:
    def __init__(self, repository):
        self.repository = repository

    def preview_edit(self, note_id, expected_head, markdown):
        note = self.repository.get(note_id)
        if note['head'] != expected_head:
            raise RepositoryError('revision_changed')
        revision = next(row for row in note['revisions'] if row['id'] == note['head'])
        if not revision['payload'].get('source', {}).get('knowledge'):
            raise RepositoryError('knowledge_reference_changed')
        with closing(self.repository.database.connect()) as connection:
            notes = self.heads(connection)
        maintained = maintain_structure(markdown, previous=revision['payload']['markdown'], seed=note_id, defer_links=True)
        structures = {key: row['structure'] for key, row in notes.items()}
        structures[note_id] = maintained['structure']
        related = []
        for key, row in notes.items():
            body = maintained['markdown'] if key == note_id else row['markdown']
            updated = sync_references(body, key, structures)
            if key == note_id:
                maintained = {'markdown': updated, 'structure': structure(updated)}
            elif updated != body:
                related.append({'note_id': key, 'expected_head': row['revision_id'], 'markdown': updated})
        return {**maintained, 'related': related, 'dependencies': {key: row['revision_id'] for key, row in notes.items()}}

    def revise_edit(self, note_id, markdown, *, expected_head, operation_id, related, dependencies):
        request = {'note_id': note_id, 'markdown': markdown, 'expected_head': expected_head,
                   'related': related, 'dependencies': dependencies}
        with self.repository.database.transaction() as connection:
            saved = self.repository.receipt(connection, operation_id, 'knowledge_edit', request)
            if saved is not None:
                return saved
            notes = self.heads(connection)
            if dependencies != {key: row['revision_id'] for key, row in notes.items()}:
                raise RepositoryError('revision_changed')
            preview = self.preview_edit(note_id, expected_head, markdown)
            if preview['markdown'] != markdown or preview['related'] != related:
                raise RepositoryError('knowledge_reference_changed')
            documents = [{'note_id': note_id, 'expected_head': expected_head, 'markdown': markdown}, *related]
            operations = {row['note_id']: internal_identity('knowledge-edit', digest([operation_id, row['note_id']])) for row in documents}
            revisions = {key: internal_identity('revision', operation) for key, operation in operations.items()}
            results = {}
            for row in documents:
                metadata = {key: deepcopy(value) for key, value in notes[row['note_id']].items() if key not in ('markdown', 'revision_id')}
                parsed = structure(row['markdown'])
                metadata['bindings'] = [item for item in metadata.get('bindings', []) if item['anchor'] in parsed['anchors']]
                metadata['references'] = [{**link, 'revision_id': revisions.get(link['note_id'], dependencies.get(link['note_id']))}
                                          for link in parsed['links']]
                results[row['note_id']] = self.repository.revise(row['note_id'], row['markdown'],
                    expected_head=row['expected_head'], operation_id=operations[row['note_id']], connection=connection, knowledge=metadata)
            self.check_links(connection)
            result = {**results[note_id], 'related': results}
            self.repository.save_receipt(connection, operation_id, 'knowledge_edit', request, result)
            self.repository.fault('knowledge_edit_before_commit')
        self.repository.fault('knowledge_edit_after_commit')
        return result

    def heads(self, connection):
        result = {}
        for row in connection.execute('SELECT r.id,r.note_id,r.payload,r.digest FROM note_revisions r '
                'JOIN note_records n ON n.head=r.id WHERE n.trashed IS NULL'):
            payload = json.loads(row['payload'])
            knowledge = payload.get('source', {}).get('knowledge')
            if knowledge is not None:
                resources = sorted(item[0] for item in connection.execute(
                    "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (row['id'],)))
                if digest({'payload': revision_payload(payload), 'resources': resources}) != row['digest']:
                    raise RepositoryError('revision_integrity')
                if (not isinstance(knowledge, dict) or knowledge.get('version') != 1
                        or knowledge.get('confirmed') is not True
                        or knowledge.get('structure') != structure(payload['markdown'])
                        or any(binding['anchor'] not in knowledge['structure']['anchors'] for binding in knowledge.get('bindings', []))):
                    raise RepositoryError('knowledge_state_invalid')
                result[row['note_id']] = {'revision_id': row['id'], 'markdown': payload['markdown'],
                                         **deepcopy(knowledge)}
        return result

    def check_links(self, connection):
        notes = self.heads(connection)
        for record in notes.values():
            for link in record['structure']['links']:
                target = notes.get(link['note_id'])
                if not target or link['anchor'] not in target['structure']['anchors']:
                    raise RepositoryError('knowledge_reference_changed')
            for reference in markdown_targets(record['markdown']):
                if reference['image'] or not reference['target'].startswith('bilinote://'):
                    continue
                link = note_link(reference['target'])
                number = re.match(r'^(\d+(?:\.\d+)+)(?:\s|节|$)', reference['label'])
                if number and not any(row['anchor'] == link['anchor'] and row['number'] == number[1]
                                      for row in notes[link['note_id']]['structure']['headings']):
                    raise RepositoryError('knowledge_reference_changed')
        return notes

    def listing(self, course_id):
        with closing(self.repository.database.connect()) as connection:
            return [{'note_id': key, **row} for key, row in self.heads(connection).items()
                    if row['course_id'] == identity(course_id)]

    def localize_images(self, documents, *, operation_id, authorized=False, evidence=()):
        from .covers import fetch_cover
        from .provenance import Provenance
        result = deepcopy(documents)
        for document in result:
            available, resources, replacements, images = {}, set(), {}, []
            with closing(self.repository.database.connect()) as connection:
                for source in document['sources']:
                    row = connection.execute('SELECT payload FROM note_revisions WHERE note_id=? AND id=?',
                        (source['note_id'], source['revision_id'])).fetchone()
                    if row is None:
                        raise RepositoryError('source_revision_changed')
                    body = json.loads(row['payload'])['markdown']
                    resources.update(item[0] for item in connection.execute(
                        "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (source['revision_id'],)))
                    for _, url in image_targets(body):
                        available[url] = {'note_id': source['note_id'], 'revision_id': source['revision_id']}
                    for mapping in Provenance.maps(connection, source['revision_id']):
                        if mapping['state'] == 'ready' and mapping['original'] in available:
                            replacements[mapping['original']] = '/api/note-repository/resources/' + mapping['resource_id']
                            resources.add(mapping['resource_id'])
                if document['expected_head']:
                    resources.update(row[0] for row in connection.execute(
                        "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (document['expected_head'],)))
            for source in evidence:
                if source.get('id') in {row['id'] for row in document.get('evidence', [])} and source.get('representation') == 'body':
                    for _, url in image_targets(source.get('content', '')):
                        available[url] = {key: source[key] for key in ('id', 'kind', 'url') if key in source}
            for _, url in image_targets(document['markdown']):
                if url in replacements:
                    continue
                local = re.fullmatch(r'/api/note-repository/resources/([a-f0-9]{64})', url)
                if local and local[1] in resources:
                    continue
                if not authorized or url not in available or not url.startswith(('https://', 'http://')):
                    raise RepositoryError('knowledge_image_authorization_required', 403)
                key = 'knowledge-image:' + digest([operation_id, url])
                with self.repository.database.transaction() as connection:
                    saved = connection.execute('SELECT value FROM repository_meta WHERE key=?', (key,)).fetchone()
                    cached = json.loads(saved[0]) if saved else None
                    if cached is None:
                        connection.execute('INSERT INTO repository_meta(key,value) VALUES(?,?)',
                            (key, canonical({'status': 'started'})))
                if cached and cached['status'] != 'complete':
                    raise RepositoryError('knowledge_image_save_pending')
                if cached is None:
                    data, mime = fetch_cover(url)
                    resource = self.repository.resources.put(io.BytesIO(data), mime=mime)
                    cached = {'status': 'complete', 'resource_id': resource['id'], 'url': url, 'source': available[url]}
                    with self.repository.database.transaction() as connection:
                        connection.execute('UPDATE repository_meta SET value=? WHERE key=?', (canonical(cached), key))
                resources.add(cached['resource_id'])
                replacements[url] = '/api/note-repository/resources/' + cached['resource_id']
                images.append({'cache_key': key, **cached})
            document['markdown'] = replace_images(document['markdown'], replacements)
            document['resources'] = sorted(resources)
            document['images'] = images
        return result

    def publish(self, course_id, documents, *, operation_id, allowed_sources, context=None):
        course_id, operation_id = identity(course_id), identity(operation_id)
        if not isinstance(documents, list) or not documents:
            raise RepositoryError('knowledge_documents_required', 422)
        allowed = {identity(key): identity(value) for key, value in allowed_sources.items()}
        request = {'course_id': course_id, 'documents': documents, 'allowed_sources': allowed, 'context': context}
        with self.repository.database.transaction() as connection:
            saved = self.repository.receipt(connection, operation_id, 'knowledge_publish', request)
            if saved is not None:
                return saved
            ids = [identity(row.get('note_id')) for row in documents if isinstance(row, dict)]
            if len(ids) != len(documents) or len(set(ids)) != len(ids):
                raise RepositoryError('knowledge_documents_invalid', 422)
            old_notes = self.heads(connection)
            target_revisions = {key: value['revision_id'] for key, value in old_notes.items()}
            target_revisions.update({row['note_id']: row.get('revision_id') or internal_identity('revision',
                internal_identity('knowledge-note', digest([operation_id, row['note_id']]))) for row in documents})
            results = []
            for row in documents:
                if (set(row) - {'note_id', 'expected_head', 'revision_id', 'markdown', 'module_id', 'sources', 'resources', 'bindings', 'evidence', 'images'}
                        or not {'note_id', 'expected_head', 'markdown', 'module_id', 'sources'} <= set(row)):
                    raise RepositoryError('knowledge_documents_invalid', 422)
                sources = row['sources']
                if not isinstance(sources, list) or (not sources and not any(
                        evidence.get('representation') == 'body' for evidence in row.get('evidence', []) if isinstance(evidence, dict))):
                    raise RepositoryError('knowledge_sources_required', 422)
                for source in sources:
                    if (not isinstance(source, dict) or set(source) != {'note_id', 'revision_id'}
                            or allowed.get(source['note_id']) != source['revision_id']):
                        raise RepositoryError('source_denied', 403)
                    self.repository._note(connection, source['note_id'])
                    if not connection.execute('SELECT 1 FROM note_revisions WHERE id=? AND note_id=?',
                                               (source['revision_id'], source['note_id'])).fetchone():
                        raise RepositoryError('source_revision_changed')
                metadata = {'version': 1, 'course_id': course_id, 'module_id': identity(row['module_id']),
                            'sources': deepcopy(sources), 'bindings': deepcopy(row.get('bindings', [])),
                            'evidence': deepcopy(row.get('evidence', []))}
                metadata['images'] = deepcopy(row.get('images', []))
                parsed = structure(row['markdown'])
                if not isinstance(metadata['bindings'], list) or any(not isinstance(binding, dict) or
                        set(binding) != {'knowledge_id', 'anchor'} or not isinstance(binding['knowledge_id'], str)
                        or binding['anchor'] not in parsed['anchors'] for binding in metadata['bindings']):
                    raise RepositoryError('knowledge_binding_invalid', 422)
                for link in parsed['links']:
                    old_target = old_notes.get(link['note_id'])
                    if (link['note_id'] not in ids and (not old_target or
                            (old_target['course_id'] != course_id and allowed.get(link['note_id']) != old_target['revision_id']))):
                        raise RepositoryError('source_denied', 403)
                metadata['references'] = [{**link, 'revision_id': target_revisions.get(link['note_id'])}
                                          for link in parsed['links']]
                existing = connection.execute('SELECT head FROM note_records WHERE id=?', (row['note_id'],)).fetchone()
                if existing is None:
                    if row['expected_head'] is not None:
                        raise RepositoryError('revision_changed')
                    self.repository.create_note(note_id=row['note_id'], connection=connection)
                else:
                    prior = connection.execute('SELECT payload FROM note_revisions WHERE id=?', (existing['head'],)).fetchone()
                    old = json.loads(prior['payload']).get('source', {}).get('knowledge') if prior else None
                    if not old or old['course_id'] != course_id or old['module_id'] != metadata['module_id']:
                        raise RepositoryError('knowledge_owner_changed')
                permitted = {ref[0] for source in sources for ref in connection.execute(
                    "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?",
                    (source['revision_id'],))}
                if existing:
                    permitted.update(ref[0] for ref in connection.execute(
                        "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (existing['head'],)))
                for image in metadata['images']:
                    cached = connection.execute('SELECT value FROM repository_meta WHERE key=?', (image['cache_key'],)).fetchone()
                    if not cached or json.loads(cached[0]) != {key: value for key, value in image.items() if key != 'cache_key'}:
                        raise RepositoryError('source_denied', 403)
                    permitted.add(image['resource_id'])
                resources = row.get('resources', sorted(permitted))
                if not isinstance(resources, list) or any(resource not in permitted for resource in resources):
                    raise RepositoryError('source_denied', 403)
                results.append(self.repository.revise(row['note_id'], row['markdown'],
                    expected_head=row['expected_head'], operation_id=internal_identity('knowledge-note', digest([operation_id, row['note_id']])),
                    revision_id=row.get('revision_id'), knowledge=metadata, resources=resources, connection=connection))
            notes = self.check_links(connection)
            group_id = internal_identity('knowledge-course', course_id)
            title = next(iter(notes[key]['structure']['title'] for key in ids))
            connection.execute('INSERT INTO note_groups(id,name,created,metadata) VALUES(?,?,?,?) '
                'ON CONFLICT(id) DO NOTHING', (group_id, title, self.repository.clock(), canonical({'kind': 'manual'})))
            for note_id in ids:
                membership = connection.execute('SELECT group_id,position FROM note_memberships WHERE note_id=?', (note_id,)).fetchone()
                position = membership['position'] if membership['group_id'] == group_id else connection.execute(
                    'SELECT COALESCE(MAX(position),-1)+1 FROM note_memberships WHERE group_id=?', (group_id,)).fetchone()[0]
                connection.execute('UPDATE note_memberships SET group_id=?,position=?,automatic=0 WHERE note_id=?',
                                   (group_id, position, note_id))
            result = {'course_id': course_id, 'operation_id': operation_id, 'documents': results,
                      'context': deepcopy(context), 'saved': True}
            self.repository.save_receipt(connection, operation_id, 'knowledge_publish', request, result)
            self.repository.fault('knowledge_before_commit')
        self.repository.fault('knowledge_after_commit')
        return result

    def receipt(self, course_id, operation_id):
        with closing(self.repository.database.connect()) as connection:
            row = connection.execute("SELECT result FROM note_receipts WHERE id=? AND kind='knowledge_publish'",
                                     (identity(operation_id),)).fetchone()
            result = json.loads(row[0]) if row else None
            if result and result['course_id'] != identity(course_id):
                raise RepositoryError('source_denied', 403)
            return result

    def export(self, course_id, *, allowed_notes, note_id=None, revision_id=None):
        allowed = {identity(key) for key in allowed_notes}
        with closing(self.repository.database.connect()) as connection:
            connection.execute('BEGIN')
            notes = self.heads(connection)
            if note_id is not None:
                identity(note_id)
                if note_id not in notes or notes[note_id]['course_id'] != identity(course_id):
                    raise RepositoryError('knowledge_export_denied', 403)
                if revision_id is not None:
                    revision = connection.execute('SELECT * FROM note_revisions WHERE note_id=? AND id=?',
                                                  (note_id, identity(revision_id))).fetchone()
                    if revision is None:
                        raise RepositoryError('revision_unavailable')
                    payload = revision_payload(json.loads(revision['payload']))
                    resources = sorted(row[0] for row in connection.execute(
                        "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (revision_id,)))
                    if digest({'payload': payload, 'resources': resources}) != revision['digest']:
                        raise RepositoryError('revision_integrity')
                    metadata = payload['source'].get('knowledge')
                    if not metadata or metadata['course_id'] != course_id or metadata.get('confirmed') is not True:
                        raise RepositoryError('knowledge_export_denied', 403)
                    notes[note_id] = {**metadata, 'revision_id': revision_id, 'markdown': payload['markdown']}
                todo = [note_id]
            else:
                if revision_id is not None:
                    raise RepositoryError('invalid_input', 422)
                todo = [key for key, row in notes.items() if row['course_id'] == identity(course_id)]
            result, seen = [], set()
            while todo:
                key = todo.pop(0)
                if key in seen:
                    continue
                if key not in allowed or key not in notes:
                    raise RepositoryError('knowledge_export_denied', 403)
                seen.add(key)
                row = notes[key]
                for link in row['structure']['links']:
                    target = notes.get(link['note_id'])
                    if target is None or link['anchor'] not in target['structure']['anchors']:
                        raise RepositoryError('knowledge_reference_changed')
                    todo.append(link['note_id'])
                resources = [dict(item) for item in connection.execute('SELECT r.* FROM note_resources r '
                    "JOIN note_resource_refs f ON f.resource_id=r.id WHERE f.owner_kind='revision' AND f.owner_id=?",
                    (row['revision_id'],))]
                result.append({'note_id': key, **row, 'resources': resources})
            return {'course_id': course_id, 'documents': result}
