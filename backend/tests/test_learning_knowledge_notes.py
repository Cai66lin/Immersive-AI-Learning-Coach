"""知识文章结构、来源和关联文档的合成验收。"""

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
from bilinote_runtime.note_repository.knowledge_markdown import structure
from unittest.mock import patch
import base64


def article(title='中断与恢复', anchor='k-interrupt', extra=''):
    return f'# {title}\n\n## 目录\n\n[概念](#{anchor})\n\n## 1 恢复\n\n上位说明。\n\n<a id="{anchor}"></a>\n### 1.1 概念\n\ninterrupt 原文及完整限定。\n{extra}'


class KnowledgeNoteTests(RepositoryCase):
    def test_reorder_previews_and_atomically_updates_cross_document_reference_labels(self):
        before = article(extra='\n<a id="k-second"></a>\n### 1.2 后续机制\n独有内容。\n')
        referencing = article('相关模块', 'k-other', '\n[mechanism]: bilinote://note/knowledge-a#k-second\n\n[1.2 后续机制][mechanism]\n')
        self.commit([self.document(markdown=before), self.document('knowledge-b', referencing)])
        head = self.repository.get('knowledge-a')['head']
        reordered = before.replace('<a id="k-second"></a>\n### 1.2 后续机制\n独有内容。', '')
        reordered = reordered.replace('<a id="k-interrupt"></a>', '<a id="k-second"></a>\n### 1.1 后续机制\n独有内容。\n\n<a id="k-interrupt"></a>')
        preview = self.notes.preview_edit('knowledge-a', head, reordered)
        self.assertEqual([row['note_id'] for row in preview['related']], ['knowledge-b'])
        self.assertIn('[1.1 后续机制](bilinote://note/knowledge-a#k-second)', preview['related'][0]['markdown'])
        arguments = dict(expected_head=head, operation_id='reorder', related=preview['related'], dependencies=preview['dependencies'])
        self.assertEqual(self.notes.preview_edit('knowledge-a', head, preview['markdown']), preview)
        self.repository.fault = lambda point: (_ for _ in ()).throw(OSError('合成原子提交失败')) if point == 'knowledge_edit_before_commit' else None
        with self.assertRaises(OSError):
            self.notes.revise_edit('knowledge-a', preview['markdown'], **arguments)
        self.assertEqual(self.repository.get('knowledge-a')['head'], head)
        self.repository.fault = lambda point: None
        saved = self.notes.revise_edit('knowledge-a', preview['markdown'], **arguments)
        self.assertEqual(saved, self.notes.revise_edit('knowledge-a', preview['markdown'], **arguments))
        other = self.repository.get('knowledge-b')['revisions'][0]['payload']['markdown']
        self.assertIn('[1.1 后续机制]', other)

    def test_reference_definition_before_use_and_code_remain_exact_when_number_changes(self):
        from bilinote_runtime.note_repository.knowledge_markdown import maintain_structure
        body = article(extra='\n[ref]: #k-second\n\n[1.2 第二点][ref]\n\n<a id="k-second"></a>\n### 1.2 第二点\n原文\n')
        body = body.replace('### 1.2 第二点', '### 1.3 第二点').replace('### 1.1 概念', '### 1.1 概念\n\n<a id="k-middle"></a>\n### 1.2 中间点\n')
        body += '\n```md\n[1.2 第二点][ref]\n```\n'
        updated = maintain_structure(body)['markdown']
        self.assertIn('[1.3 第二点](#k-second)', updated)
        self.assertIn('```md\n[1.2 第二点][ref]\n```', updated)

    def test_removal_does_not_rebind_to_same_named_anchor_in_an_unrelated_article(self):
        first = article(extra='\n[1.1 概念](#k-interrupt)\n')
        self.commit([self.document(markdown=first), self.document('unrelated', article())])
        head = self.repository.get('knowledge-a')['head']
        removed = first.replace('<a id="k-interrupt"></a>', '<a id="k-replacement"></a>')
        with self.assertRaisesRegex(RepositoryError, 'knowledge_reference_changed'):
            self.notes.preview_edit('knowledge-a', head, removed)
        self.assertEqual(self.repository.get('knowledge-a')['head'], head)

    def setUp(self):
        super().setUp()
        self.note_run()
        self.source = self.publish()
        self.notes = KnowledgeNotes(self.repository)

    def document(self, identifier='knowledge-a', markdown=None, head=None):
        return {'note_id': identifier, 'expected_head': head, 'module_id': identifier,
                'markdown': article() if markdown is None else markdown,
                'sources': [{'note_id': 'note-1', 'revision_id': self.source['revision_id']}]}

    def commit(self, documents, operation='publish-a'):
        return self.notes.publish('course-a', documents, operation_id=operation,
                                  allowed_sources={'note-1': self.source['revision_id']})

    def test_document_uses_same_repository_body_and_preserves_exact_markdown(self):
        body = article(extra='\n```python\n#### 这是代码示例\nprint("Reasoning")\n```\n')
        saved = self.commit([self.document(markdown=body)])
        self.assertEqual(self.repository.get('knowledge-a')['revisions'][0]['payload']['markdown'], body)
        self.assertEqual(self.notes.listing('course-a')[0]['revision_id'], saved['documents'][0]['revision_id'])
        self.assertEqual(saved, self.commit([self.document(markdown=body)]))
        self.assertIsNone(self.repository.get('knowledge-a')['run'])

    def test_mutual_links_publish_together_and_record_used_revisions(self):
        first = self.document(markdown=article(extra='[配套知识](bilinote://note/knowledge-b#k-other)'))
        second = self.document('knowledge-b', article('成果复用', 'k-other', '[恢复](bilinote://note/knowledge-a#k-interrupt)'))
        saved = self.commit([first, second])
        detail = self.repository.get('knowledge-a')['revisions'][0]
        self.assertEqual(detail['payload']['source']['knowledge']['references'][0]['revision_id'], saved['documents'][1]['revision_id'])

    def test_failed_dependent_document_rolls_back_entire_group(self):
        with self.assertRaisesRegex(RepositoryError, 'knowledge_reference_changed'):
            self.commit([self.document(markdown=article(extra='[缺失](bilinote://note/knowledge-b#k-other)')),
                         self.document('knowledge-b', article('配套', 'k-different'))])
        self.assertEqual(self.notes.listing('course-a'), [])
        self.assertEqual([row['id'] for row in self.repository.list()['notes']], ['note-1'])

    def test_structure_preview_reuses_current_head_without_publishing(self):
        self.commit([self.document()])
        before = self.repository.get('knowledge-a')
        source = article().replace('### 1.1 ', '### ')
        preview = self.notes.preview_edit('knowledge-a', before['head'], source)
        self.assertIn('### 1.1 ', preview['markdown'])
        self.assertEqual(self.repository.get('knowledge-a'), before)
        with self.assertRaisesRegex(RepositoryError, 'revision_changed'):
            self.notes.preview_edit('knowledge-a', 'unknown-head', source)

    def test_removing_referenced_anchor_requires_updating_incoming_links(self):
        self.commit([self.document(), self.document('knowledge-b', article('配套', 'k-other',
                    '[概念](bilinote://note/knowledge-a#k-interrupt)'))])
        head = self.repository.get('knowledge-a')['head']
        with self.assertRaisesRegex(RepositoryError, 'knowledge_reference_changed'):
            self.repository.revise('knowledge-a', article(anchor='k-new'), expected_head=head, operation_id='bad-edit')
        self.assertEqual(self.repository.get('knowledge-a')['head'], head)

    def test_sources_and_foreign_course_ownership_are_checked(self):
        bad = self.document()
        bad['sources'][0]['revision_id'] = 'unknown'
        with self.assertRaisesRegex(RepositoryError, 'source_denied'):
            self.commit([bad])
        saved = self.commit([self.document()])
        foreign = self.document(head=saved['documents'][0]['revision_id'])
        with self.assertRaisesRegex(RepositoryError, 'knowledge_owner_changed'):
            self.notes.publish('other-course', [foreign], operation_id='foreign',
                               allowed_sources={'note-1': self.source['revision_id']})

    def test_manual_removal_with_no_incoming_links_retires_only_missing_bindings(self):
        value = self.document()
        value['bindings'] = [{'knowledge_id': 'interrupt', 'anchor': 'k-interrupt'}]
        self.commit([value])
        head = self.repository.get('knowledge-a')['head']
        self.repository.revise('knowledge-a', article(anchor='k-new'), expected_head=head, operation_id='remove-section')
        self.assertEqual(self.notes.listing('course-a')[0]['bindings'], [])

    def test_structure_preserves_parallel_nodes_and_rejects_broken_hierarchy(self):
        body = article(extra='\n<a id="k-parallel"></a>\n### 1.2 幂等\n\n并列知识。\n')
        headings = structure(body)['headings']
        self.assertEqual([row['parent'] for row in headings if row['level'] == 3], ['1', '1'])
        for invalid in (body.replace('### 1.2', '#### 1.2'), body.replace('### 1.2', '### 1.3.1'),
                        body.replace('### 1.2', '### 1.3'), body.replace('k-parallel', 'k-interrupt')):
            with self.assertRaises(RepositoryError):
                structure(invalid)

    def image_document(self):
        self.note_run('image-source', 'image-source-run')
        source = self.publish('image-source-run', '![机制](https://example.com/mechanism.png)')
        document = self.document(markdown=article(extra='![机制](https://example.com/mechanism.png)'))
        document['sources'] = [{'note_id': 'image-source', 'revision_id': source['revision_id']}]
        return document, source

    def test_original_image_requires_separate_authorization_and_uses_one_saved_resource(self):
        document, source = self.image_document()
        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jXioAAAAASUVORK5CYII=')
        with patch('bilinote_runtime.note_repository.covers.fetch_cover', return_value=(png, 'image/png')) as fetch:
            with self.assertRaisesRegex(RepositoryError, 'knowledge_image_authorization_required'):
                self.notes.localize_images([document], operation_id='image-op')
            fetch.assert_not_called()
            converted = self.notes.localize_images([document], operation_id='image-op', authorized=True)
            self.assertEqual(converted, self.notes.localize_images([document], operation_id='image-op', authorized=True))
            self.assertEqual(fetch.call_count, 1)
        self.notes.publish('course-a', converted, operation_id='image-op', allowed_sources={'image-source': source['revision_id']})
        exported = self.notes.export('course-a', allowed_notes=['knowledge-a'])
        self.assertEqual(len(exported['documents'][0]['images']), 1)
        self.assertNotIn('https://example.com/mechanism.png', exported['documents'][0]['markdown'])

    def test_unknown_or_uncertain_image_never_triggers_an_extra_download(self):
        document, _ = self.image_document()
        with patch('bilinote_runtime.note_repository.covers.fetch_cover', side_effect=OSError('synthetic failed')) as fetch:
            unknown = {**document, 'markdown': article(extra='![外图](https://example.com/other.png)')}
            with self.assertRaisesRegex(RepositoryError, 'knowledge_image_authorization_required'):
                self.notes.localize_images([unknown], operation_id='unknown', authorized=True)
            fetch.assert_not_called()
            with self.assertRaises(OSError):
                self.notes.localize_images([document], operation_id='uncertain', authorized=True)
            with self.assertRaisesRegex(RepositoryError, 'knowledge_image_save_pending'):
                self.notes.localize_images([document], operation_id='uncertain', authorized=True)
            self.assertEqual(fetch.call_count, 1)

    def test_image_rewrite_preserves_examples_and_reference_style_image(self):
        from bilinote_runtime.note_repository.knowledge_markdown import image_targets, replace_images
        source = '![原图][mechanism]\n\n[mechanism]: https://example.com/a.png\n\n`![代码](https://example.com/a.png)`\n\n```md\n![代码](https://example.com/a.png)\n```\n'
        self.assertEqual(len(image_targets(source)), 1)
        replaced = replace_images(source, {'https://example.com/a.png': '/api/local'})
        self.assertIn('[mechanism]: /api/local', replaced)
        self.assertEqual(replaced.count('![代码](https://example.com/a.png)'), 2)

    def test_reference_labels_follow_first_definition_and_reader_unicode_rules(self):
        from bilinote_runtime.note_repository.knowledge_markdown import markdown_targets, replace_images
        for label, definition in [('ref', 'REF'), ('Straße', 'STRASSE'), ('ϴ', 'Θ')]:
            with self.subTest(label=label):
                body = f'[B][{label}]\n\n[{definition}]: bilinote://note/knowledge-b#k-b\n[{label}]: https://example.invalid/later\n'
                self.assertEqual(structure(article(extra=body))['links'], [{'note_id': 'knowledge-b', 'anchor': 'k-b'}])
        self.assertEqual(markdown_targets('[B][label\u00a0A]\n\n[label A]: bilinote://note/knowledge-b#k-b'), [])
        first = '/api/note-repository/resources/' + 'a' * 64
        later = '/api/note-repository/resources/' + 'b' * 64
        example = f'\n```md\n![代码][ref]\n[ref]: {later}\n```\n'
        body = f'![配图][ref]\n\n[ref]: {first}\n[REF]: {later}\n' + example
        targets = markdown_targets(body)
        self.assertEqual([row['target'] for row in targets], [first])
        changed = replace_images(body, {first: 'assets/first.png'})
        self.assertIn('[ref]: assets/first.png', changed)
        self.assertIn(f'[REF]: {later}', changed)
        self.assertTrue(changed.endswith(example))
