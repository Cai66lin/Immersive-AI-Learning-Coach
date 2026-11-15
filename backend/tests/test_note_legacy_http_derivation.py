"""仅用合成旧包验证HTTP头衍生，不读取现行资料或运行配置。"""

import hashlib
import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from note_repository_test_support import RepositoryCase, RepositoryError
import test_note_legacy_conversion_core as legacy_tests
from bilinote_runtime.legacy_note_conversion import convert
from bilinote_runtime.note_repository.contracts import canonical, digest, require_public_metadata
from bilinote_runtime.note_repository.archive import file_digest
from bilinote_runtime.note_repository.provenance import source_note_id
from bilinote_runtime.note_repository.repository import NoteRepository

old_package = legacy_tests.old_package


def add_json(folder, manifest, value, *, relative='data/synthetic.json', owners=None):
    raw = value if isinstance(value, bytes) else canonical(value).encode('utf-8')
    sha = hashlib.sha256(raw).hexdigest()
    (folder / 'blobs' / sha).write_bytes(raw)
    manifest['files'].append({'path': relative, 'sha256': sha, 'bytes': len(raw),
        'source_path': str(Path(manifest['source_root']) / relative),
        'owners': owners or ['task-a']})
    (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
    return raw, sha


class HttpDerivationTests(RepositoryCase):
    def derive(self, raw, **kwargs):
        from bilinote_runtime.legacy_note_conversion.http_derivation import derive_json_resource
        return derive_json_resource(raw, source_sha256=kwargs.get('sha', hashlib.sha256(raw).hexdigest()),
                                    source_bytes=kwargs.get('size', len(raw)))

    def test_nested_normalized_header_blocks_removed_without_touching_body(self):
        body = '正文示例 {"http_headers":{"Authorization":"示例"},"api_key":"示例"}'
        source = {'text': body, 'http_headers': {'Authorization': '合成值'}, 'items': [
            {'HTTP-Headers': ['整块不遍历'], 'number': 1}, {'child': {'Http_Headers': None, 'flag': False}}]}
        previous = deepcopy(source)
        raw = json.dumps(source, ensure_ascii=False, indent=2).encode('utf-8')
        result, proof = self.derive(raw)
        self.assertEqual({'text': body, 'items': [{'number': 1}, {'child': {'flag': False}}]}, json.loads(result))
        self.assertEqual(previous, source)
        self.assertEqual(3, proof['removed_count'])
        self.assertEqual(['http_headers'], proof['removed_fields'])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), proof['source_sha256'])
        self.assertEqual(hashlib.sha256(result).hexdigest(), proof['resource_id'])
        self.assertEqual(len(result), proof['bytes'])
        self.assertIs(False, proof['executable'])
        self.assertNotIn('合成值', canonical(proof))
        require_public_metadata(json.loads(result))

    def test_unmatched_json_preserves_original_bytes_and_returns_no_derivation(self):
        for raw in (b'{ "text" : "http_headers" , "n" : 1.0 }\n', b'[1,true,null,"api_key"]'):
            self.assertEqual((raw, None), self.derive(raw))

    def test_other_authentication_is_rejected_instead_of_silently_removed(self):
        for key in ('api_key', 'Authorization', 'Cookie', 'credentials', 'request_headers', 'response_headers'):
            with self.subTest(key=key), self.assertRaisesRegex(RepositoryError, 'credentials_not_allowed'):
                self.derive(canonical({'http_headers': {}, 'nested': [{key: '合成值'}]}).encode('utf-8'))

    def test_header_value_is_dropped_as_a_whole_without_inspecting_inner_keys(self):
        result, proof = self.derive(b'{"http_headers":{"api_key":"synthetic","password":"synthetic"},"text":"kept"}')
        self.assertEqual({'text': 'kept'}, json.loads(result))
        self.assertEqual(1, proof['removed_count'])

    def test_bad_source_hash_or_size_and_ambiguous_json_are_rejected(self):
        raw = b'{"http_headers":{}}'
        for kwargs in ({'sha': '0' * 64}, {'size': len(raw) + 1}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(RepositoryError, 'legacy_resource_changed'):
                self.derive(raw, **kwargs)
        for malformed in (b'{"a":1,"a":2}', b'{"a":NaN}', b'not json', b'"\xff"'):
            with self.subTest(), self.assertRaises(RepositoryError):
                self.derive(malformed)

    def test_independent_verification_rejects_non_header_changes_and_forged_proof(self):
        from bilinote_runtime.legacy_note_conversion.http_derivation import verify_json_derivation
        raw = b'{"http_headers":{},"nested":[{"n":1,"ok":true}],"text":"body"}'
        result, proof = self.derive(raw)
        verify_json_derivation(raw, result, proof)
        for update in ({'source_sha256': '0' * 64}, {'resource_id': '0' * 64}, {'removed_count': 2},
                       {'executable': True}, {'policy': 'unknown'}, {'extra': 'forbidden'}):
            forged = {**proof, **update}
            with self.subTest(update=update), self.assertRaises(RepositoryError):
                verify_json_derivation(raw, result, forged)
        for document in ({'nested': [{'n': 1}], 'text': 'body'},
                         {'nested': [{'n': True, 'ok': True}], 'text': 'body'},
                         {'nested': [{'n': 1, 'ok': True}], 'text': 'changed'}):
            changed = canonical(document).encode('utf-8')
            forged = {**proof, 'resource_id': hashlib.sha256(changed).hexdigest(), 'bytes': len(changed)}
            with self.subTest(document=document), self.assertRaises(RepositoryError):
                verify_json_derivation(raw, changed, forged)


class HttpConversionTests(RepositoryCase):
    def convert(self, folder, *, fault=None):
        return convert(folder, source_id='synthetic-source', work_dir=self.root / 'conversion-work',
                       output=self.root / 'conversion.zip', fault=fault)

    def import_zip(self):
        return legacy_tests.LegacyConversionTests.import_zip(self, self.root / 'conversion.zip')

    def test_json_derivation_roundtrip_binds_each_file_and_preserves_original_package(self):
        folder, manifest = old_package(self.root)
        body = {'markdown': '正文 http_headers 与 api_key 示例', 'http_headers': {'Authorization': '合成值'}}
        original, source_sha = add_json(folder, manifest, body)
        add_json(folder, manifest, body, relative='note_results/second.json')
        untouched, untouched_sha = add_json(folder, manifest, '{ "ordinary" : "原字节" }'.encode('utf-8'), relative='data/unmatched.json')
        before = {path.name: file_digest(path) for path in (folder / 'blobs').iterdir()}
        manifest_hash = file_digest(folder / 'manifest.json')
        receipt = self.convert(folder)
        target, checked, result = self.import_zip()
        details = target.get(source_note_id('synthetic-source', 'task-a'))['provenance']['details']['version_evidence']
        self.assertEqual(2, len(details['json_derivations']))
        mapped = {item['path']: item['resource_id'] for item in details['files']}
        proofs = {item['path']: item for item in details['json_derivations']}
        first = proofs['data/synthetic.json']
        self.assertEqual(source_sha, first['source_sha256'])
        self.assertEqual(first['resource_id'], mapped['data/synthetic.json'])
        self.assertEqual(mapped['data/synthetic.json'], mapped['note_results/second.json'])
        self.assertNotEqual(source_sha, first['resource_id'])
        self.assertIn('sanitized_json_not_executable', details['resume_blocked'])
        self.assertEqual(untouched_sha, mapped['data/unmatched.json'])
        with target.database.transaction() as connection:
            _, saved = target.resources.require(connection, first['resource_id'])
            self.assertEqual({'markdown': body['markdown']}, json.loads(saved.read_bytes()))
            _, saved = target.resources.require(connection, untouched_sha)
            self.assertEqual(untouched, saved.read_bytes())
            self.assertEqual(0, connection.execute('SELECT COUNT(*) FROM note_calls').fetchone()[0])
            self.assertIsNone(connection.execute('SELECT 1 FROM note_resources WHERE id=?', (source_sha,)).fetchone())
        self.assertEqual(before, {path.name: file_digest(path) for path in (folder / 'blobs').iterdir()})
        self.assertEqual(manifest_hash, file_digest(folder / 'manifest.json'))
        self.assertEqual(original, (folder / 'blobs' / source_sha).read_bytes())
        self.assertEqual(receipt, self.convert(folder))
        self.assertEqual(receipt['http_derivation_policy'], first['policy'])
        # 再次标准导出／导入必须保留逐文件证据，不扩展固定files条目。
        from bilinote_runtime.note_repository.archive import Archives
        archive = Archives(target)
        operation = archive.export(operation_id='synthetic-roundtrip')
        second, _, _ = legacy_tests.LegacyConversionTests.import_zip(self, archive.artifact(operation['id']),
            NoteRepository(self.root / 'second'))
        self.assertEqual(details, second.get(source_note_id('synthetic-source', 'task-a'))['provenance']['details']['version_evidence'])
        self.assertTrue(all(set(item) == {'path', 'resource_id'} for item in details['files']))

    def test_other_auth_or_damaged_blob_stops_before_work_creation(self):
        for index, value in enumerate(({'http_headers': {}, 'nested': {'api_key': '合成值'}}, b'{invalid')):
            folder, manifest = old_package(self.root / str(index))
            add_json(folder, manifest, value)
            with self.assertRaises(RepositoryError):
                self.convert(folder)
            self.assertFalse((self.root / 'conversion-work').exists())

    def test_manifest_authentication_still_rejected_without_header_exception(self):
        folder, manifest = old_package(self.root)
        manifest['http_headers'] = {'Authorization': '合成值'}
        (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
        with self.assertRaisesRegex(RepositoryError, 'credentials_not_allowed'):
            self.convert(folder)
        self.assertFalse((self.root / 'conversion-work').exists())

    def test_source_digest_mismatch_is_not_treated_as_sanitization(self):
        folder, manifest = old_package(self.root)
        _, sha = add_json(folder, manifest, {'http_headers': {}, 'keep': '合成'})
        (folder / 'blobs' / sha).write_bytes(b'{"changed":true}')
        with self.assertRaises(RepositoryError):
            self.convert(folder)
        self.assertFalse((self.root / 'conversion.zip').exists())

    def test_shared_resource_has_per_owner_evidence_and_one_resource_entity(self):
        folder, manifest = old_package(self.root)
        second = deepcopy(manifest['snapshot']['state']['tasks'][0]); second['id'] = 'task-b'
        manifest['snapshot']['state']['tasks'].append(second)
        manifest['records'].append({**deepcopy(manifest['records'][0]), 'task_id': 'task-b'})
        manifest['files'][0]['owners'].append('task-b')
        expanded = deepcopy(manifest['snapshot'])
        import base64
        image = manifest['files'][0]
        expanded['images'][0]['base64'] = base64.b64encode((folder / 'blobs' / image['sha256']).read_bytes()).decode('ascii')
        manifest['source_export_hash'] = digest(expanded)
        add_json(folder, manifest, {'http_headers': {'x': '合成'}, 'keep': '共享'}, owners=['task-a', 'task-b'])
        self.convert(folder)
        target, _, _ = self.import_zip()
        evidence = [target.get(source_note_id('synthetic-source', task))['provenance']['details']['version_evidence'] for task in ('task-a', 'task-b')]
        self.assertEqual(evidence[0]['json_derivations'], evidence[1]['json_derivations'])
        with closing(target.database.connect()) as connection:
            self.assertEqual(2, connection.execute('SELECT COUNT(*) FROM note_resources').fetchone()[0])

    def test_checkpoint_signature_and_declarations_keep_source_meaning_not_new_execution(self):
        folder, manifest = old_package(self.root)
        task = manifest['snapshot']['state']['tasks'][0]
        payload = {'provider_id': 'source', 'model_name': 'synthetic', 'video_url': 'https://example.test', 'platform': 'bilibili', 'quality': 'medium'}
        relative = 'note_results/.task_checkpoints/' + hashlib.sha256(task['id'].encode()).hexdigest() + '_g0.json'
        checkpoint = {'version': 1, 'task_id': task['id'], 'generation': 0, 'signature': digest(payload),
            'stages': {'transcript': {'full_text': '已存阶段', 'http_headers': {'x': '合成'}}}, 'artifacts': []}
        add_json(folder, manifest, checkpoint, relative=relative)
        manifest['records'][0].update(checkpoint=relative, reason='model_mapping_required', jobs=[{
            'task_id': task['id'], 'generation': 0, 'kind': 'generate', 'payload': payload, 'state': 'queued',
            'automatic_attempts': 0, 'manual': 0, 'phase': None, 'checkpoint_saved': 1, 'updated_at': 0}])
        (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
        self.convert(folder)
        target, _, _ = self.import_zip()
        note = target.get(source_note_id('synthetic-source', 'task-a'))
        evidence = note['provenance']['details']['version_evidence']
        self.assertEqual(manifest['records'][0], evidence['source_record'])
        with target.database.transaction() as connection:
            _, path = target.resources.require(connection, evidence['json_derivations'][0]['resource_id'])
            self.assertEqual(checkpoint['signature'], json.loads(path.read_bytes())['signature'])
            self.assertEqual(0, connection.execute('SELECT COUNT(*) FROM note_stages').fetchone()[0])
        self.assertIsNone(note['run'])

    def test_interruption_recovers_same_policy_and_refuses_changed_rule(self):
        from bilinote_runtime.legacy_note_conversion import http_derivation
        folder, manifest = old_package(self.root)
        add_json(folder, manifest, {'http_headers': {'x': '合成'}, 'keep': '已存'})
        def fault(point):
            if point == 'conversion_after_commit':
                raise RuntimeError('合成中断')
        with self.assertRaisesRegex(RuntimeError, '合成中断'):
            self.convert(folder, fault=fault)
        self.assertFalse((self.root / 'conversion.zip').exists())
        with patch.object(http_derivation, 'POLICY', 'unknown-rule'), self.assertRaisesRegex(RepositoryError, 'conversion_work_conflict'):
            self.convert(folder)
        self.convert(folder)
        target, _, _ = self.import_zip()
        self.assertEqual(1, len(target.get(source_note_id('synthetic-source', 'task-a'))['provenance']['details']['version_evidence']['json_derivations']))

