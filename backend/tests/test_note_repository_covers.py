"""只在显式临时根验证封面归属、失败和资料包边界。"""

import io
import json
import socket
from contextlib import closing
from unittest.mock import patch

from PIL import Image

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository import NoteRepository
from bilinote_runtime.note_repository.covers import fetch_cover
from bilinote_runtime.note_repository.operations import Operations
from bilinote_runtime.note_repository.snapshots import Snapshots


class CoverTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        stream = io.BytesIO()
        Image.new('RGB', (2, 2), 'blue').save(stream, format='PNG')
        self.image = stream.getvalue()
        self.note_run()
        self.repository.publish('run-1', {'markdown': '合成正文', 'audio_meta': {
            'title': '合成标题', 'cover_url': 'https://images.example.test/cover.png'}})

    def fetch(self, url, cancelled):
        self.assertEqual(url, 'https://images.example.test/cover.png')
        return self.image, 'image/png'

    def test_list_contains_cover_source_without_loading_detail(self):
        note = self.repository.list()['notes'][0]
        self.assertEqual(note['metadata']['audio_meta']['cover_url'], 'https://images.example.test/cover.png')
        self.assertEqual(note['cover']['state'], 'uncached')
        self.assertNotIn('markdown', note['metadata'])

    def test_restart_reuses_verified_resource_without_fetch(self):
        cached = self.repository.covers.cache('note-1', fetch=self.fetch)
        reopened = NoteRepository(self.root)
        with patch('bilinote_runtime.note_repository.covers.fetch_cover', side_effect=AssertionError('不能联网')):
            self.assertEqual(reopened.covers.cache('note-1'), cached)
        self.assertEqual(reopened.get('note-1')['cover'], cached)

    def test_failure_survives_restart_and_requires_explicit_retry(self):
        calls = []
        def unavailable(url, cancelled):
            calls.append(url)
            raise RepositoryError('cover_unavailable')
        self.assertEqual(self.repository.covers.cache('note-1', fetch=unavailable)['state'], 'failed')
        reopened = NoteRepository(self.root)
        self.assertEqual(reopened.covers.cache('note-1', fetch=unavailable)['state'], 'failed')
        self.assertEqual(len(calls), 1)
        self.assertEqual(reopened.covers.cache('note-1', retry=True, fetch=self.fetch)['state'], 'available')

    def test_shared_cover_and_both_snapshot_profiles(self):
        self.note_run('note-2', 'run-2')
        self.repository.publish('run-2', {'markdown': '第二篇合成正文', 'audio_meta': {
            'cover_url': 'https://images.example.test/cover.png'}})
        first = self.repository.covers.cache('note-1', fetch=self.fetch)
        second = self.repository.covers.cache('note-2', fetch=self.fetch)
        self.assertEqual(first['resource_id'], second['resource_id'])
        for profile in ('complete', 'results'):
            operation = 'snapshot-' + profile
            Snapshots(self.repository).capture(operation_id=operation, note_ids=['note-1'], profile=profile)
            with closing(self.repository.database.connect()) as connection:
                references = [json.loads(row[0]) for row in connection.execute(
                    "SELECT payload FROM note_snapshot_rows WHERE operation_id=? AND family='references'", (operation,))]
                resources = list(connection.execute("SELECT 1 FROM note_snapshot_rows WHERE operation_id=? AND family='resources'", (operation,)))
            self.assertEqual([row['resource_id'] for row in references if row['purpose'] == 'cover'], [first['resource_id']])
            self.assertEqual(len(resources), 1)
        self.assertEqual(self.repository.resources.collect(before=10**12), [])

    def test_corruption_is_not_reclassified_as_uncached(self):
        result = self.repository.covers.cache('note-1', fetch=self.fetch)
        with closing(self.repository.database.connect()) as connection:
            _, path = self.repository.resources.require(connection, result['resource_id'])
        path.write_bytes('合成损坏'.encode('utf-8'))
        with self.assertRaises(RepositoryError):
            self.repository.covers.cache('note-1', retry=True, fetch=lambda *_: self.fail('不能重新获取掩盖损坏'))

    def test_cancelled_download_does_not_publish_reference(self):
        cancelled = [False]
        def fetched(url, check):
            cancelled[0] = True
            return self.image, 'image/png'
        with self.assertRaises(RepositoryError) as error:
            self.repository.covers.cache('note-1', fetch=fetched, cancelled=lambda: cancelled[0])
        self.assertEqual(error.exception.code, 'cover_stopped')
        self.assertEqual(self.repository.get('note-1')['cover']['state'], 'uncached')

    def test_private_target_is_rejected_before_connect(self):
        with patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 443))]):
            with self.assertRaises(RepositoryError) as error:
                fetch_cover('https://cover.example.test/private')
        self.assertEqual(error.exception.code, 'cover_source_denied')

    def test_authentication_url_is_rejected(self):
        for url in ('https://user:password@cover.example.test/image.png',
                    'https://cover.example.test/image.png?token=synthetic'):
            with self.assertRaises(RepositoryError) as error:
                fetch_cover(url)
            self.assertEqual(error.exception.code, 'cover_source_denied')

    def test_invalid_image_does_not_become_resource(self):
        result = self.repository.covers.cache('note-1', fetch=lambda *_: (b'<html>synthetic</html>', 'image/png'))
        self.assertEqual(result, {'state': 'failed', 'reason': 'cover_invalid'})
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_resources').fetchone()[0], 0)

    def test_committed_cover_after_lost_response_is_reused_on_restart(self):
        def fail(point):
            if point == 'resource_registered': raise OSError('合成响应丢失')
        self.repository.fault = fail
        with self.assertRaises(OSError):
            self.repository.covers.cache('note-1', fetch=self.fetch)
        reopened = NoteRepository(self.root)
        result = reopened.covers.cache('note-1', fetch=lambda *_: self.fail('不能重发已提交封面'))
        self.assertEqual(result['state'], 'available')
        with closing(reopened.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resource_refs WHERE owner_kind='prepared'").fetchone()[0], 0)

    def test_disk_failure_is_not_hidden_as_network_failure(self):
        self.repository.resources.free_bytes = lambda: 0
        with self.assertRaises(RepositoryError) as error:
            self.repository.covers.cache('note-1', fetch=self.fetch)
        self.assertEqual(error.exception.code, 'disk_space')
        self.assertEqual(self.repository.get('note-1')['cover']['state'], 'uncached')

    def test_shared_cover_survives_one_purge_then_reclaims_last_reference(self):
        from bilinote_runtime.note_repository.trash import Trash
        self.note_run('note-2', 'run-2')
        self.repository.publish('run-2', {'markdown': '合成第二篇', 'audio_meta': {'cover_url': 'https://images.example.test/cover.png'}})
        first = self.repository.covers.cache('note-1', fetch=self.fetch)
        self.repository.covers.cache('note-2', fetch=self.fetch)
        trash = Trash(self.repository)
        trash.archive('note-1', item_id='trash-1');trash.purge('trash-1', operation_id='purge-1', confirmed=True)
        self.assertEqual(self.repository.resources.collect(before=10**12), [])
        self.assertEqual(self.repository.get('note-2')['cover']['resource_id'], first['resource_id'])
        trash.archive('note-2', item_id='trash-2');trash.purge('trash-2', operation_id='purge-2', confirmed=True)
        self.assertEqual([row['id'] for row in self.repository.resources.collect(before=10**12)], [first['resource_id']])

    def test_both_packages_roundtrip_existing_cover_without_network_or_text_changes(self):
        from bilinote_runtime.note_repository.archive import Archives
        from bilinote_runtime.note_repository.importer import Imports
        from bilinote_runtime.note_repository.package_reader import PackageReader
        original = self.repository.get('note-1')['revisions']
        cover = self.repository.covers.cache('note-1', fetch=self.fetch)
        for profile in ('complete', 'results'):
            exported = Archives(self.repository).export(profile=profile)
            path = Archives(self.repository).artifact(exported['id'])
            with PackageReader(path) as package:
                package.verify_resources()
                self.assertEqual(package.manifest['format'], 'bilinote-notes-zip-v1')
            target = NoteRepository(self.root / ('target-' + profile), free_bytes=lambda: 20 * 1024**3)
            imports = Imports(target)
            operation = imports.create()
            with path.open('rb') as stream:
                imports.upload(operation['id'], stream)
            checked = imports.preflight(operation['id'])
            imports.publish(checked['id'])
            detail = target.get('note-1')
            self.assertEqual(detail['cover'], cover)
            self.assertEqual(detail['revisions'][0]['payload'], original[0]['payload'])
            self.assertEqual(target.resources.collect(before=10**12), [])

    def test_packages_do_not_fetch_uncached_or_failed_covers(self):
        from bilinote_runtime.note_repository.archive import Archives
        with patch('bilinote_runtime.note_repository.covers.fetch_cover', side_effect=AssertionError('资料交换不联网补齐封面')):
            for profile in ('complete', 'results'):
                self.assertEqual(Archives(self.repository).export(profile=profile)['state'], 'completed')

    def test_install_before_commit_interruption_is_not_automatically_refetched_or_published(self):
        from bilinote_runtime.note_repository.runtime import NoteRuntime
        def fail(point):
            if point == 'resource_installed': raise OSError('合成提交前中断')
        self.repository.fault = fail
        with self.assertRaises(OSError):
            self.repository.covers.cache('note-1', fetch=self.fetch)
        runtime = NoteRuntime(self.root, free_bytes=lambda: 20 * 1024**3)
        try:
            self.assertEqual(runtime.repository.covers.cache('note-1', fetch=lambda *_: self.fail('不能自动重发'))['state'], 'failed')
            with closing(runtime.repository.database.connect()) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resource_refs WHERE purpose='cover'").fetchone()[0], 0)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_resource_preparations').fetchone()[0], 0)
            self.assertEqual(runtime.repository.covers.cache('note-1', retry=True, fetch=self.fetch)['state'], 'available')
        finally:
            runtime.close()

    def fake_transport(self, response):
        class Stream:
            def __init__(self): self.sent = []
            def settimeout(self, value): pass
            def connect(self, address): self.address = address
            def sendall(self, value): self.sent.append(value)
            def makefile(self, *args): return io.BytesIO(response)
            def shutdown(self, how): pass
            def close(self): pass
        stream = Stream()
        class Context:
            def wrap_socket(self, value, server_hostname):
                self.server_hostname = server_hostname
                return value
        return stream, Context()

    def test_public_transport_pins_validated_ip_and_never_adds_authentication(self):
        response = b'HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: ' + str(len(self.image)).encode() + b'\r\n\r\n' + self.image
        stream, context = self.fake_transport(response)
        with patch('socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]) as dns, \
             patch('socket.socket', return_value=stream), patch('ssl.create_default_context', return_value=context):
            data, mime = fetch_cover('https://images.example.test/cover.png')
        self.assertEqual(data, self.image);self.assertEqual(mime, 'image/png')
        self.assertEqual(dns.call_count, 1);self.assertEqual(stream.address, ('8.8.8.8', 443))
        self.assertEqual(context.server_hostname, 'images.example.test')
        sent = b''.join(stream.sent).lower()
        self.assertNotIn(b'authorization:', sent);self.assertNotIn(b'cookie:', sent)

    def test_redirect_to_private_network_stops_before_second_request(self):
        stream, context = self.fake_transport(b'HTTP/1.1 302 Found\r\nLocation: https://internal.example.test/image.png\r\nContent-Length: 0\r\n\r\n')
        answers = [[(2,1,6,'',('8.8.8.8',443))],[(2,1,6,'',('127.0.0.1',443))]]
        with patch('socket.getaddrinfo', side_effect=answers), patch('socket.socket', return_value=stream) as transport, \
             patch('ssl.create_default_context', return_value=context):
            with self.assertRaises(RepositoryError) as error: fetch_cover('https://images.example.test/cover.png')
        self.assertEqual(error.exception.code, 'cover_source_denied');self.assertEqual(transport.call_count, 1)

    def test_incomplete_transfer_and_active_content_are_not_images(self):
        responses = [b'HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 10000\r\n\r\n'+self.image,
                     b'HTTP/1.1 200 OK\r\nContent-Type: image/svg+xml\r\nContent-Length: 0\r\n\r\n']
        for response in responses:
            stream, context = self.fake_transport(response)
            with patch('socket.getaddrinfo', return_value=[(2,1,6,'',('8.8.8.8',443))]), patch('socket.socket', return_value=stream), \
                 patch('ssl.create_default_context', return_value=context):
                with self.assertRaises(RepositoryError): fetch_cover('https://images.example.test/cover.png')
