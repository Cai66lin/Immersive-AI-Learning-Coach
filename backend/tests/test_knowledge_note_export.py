"""课程导出只取必要引用闭包，拒绝未授权或失效目标。"""

import test_learning_knowledge_notes as support
from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.knowledge import KnowledgeNotes


class KnowledgeExportTests(RepositoryCase):
    document = support.KnowledgeNoteTests.document
    commit = support.KnowledgeNoteTests.commit

    def setUp(self):
        super().setUp()
        self.note_run()
        self.source = self.publish()
        self.notes = KnowledgeNotes(self.repository)

    def test_export_dependency_closure_handles_cycles_without_unrelated_notes(self):
        self.commit([self.document(markdown=support.article(extra='[B](bilinote://note/knowledge-b#k-b)')),
            self.document('knowledge-b', support.article('B模块', 'k-b', '[A](bilinote://note/knowledge-a#k-interrupt)'))])
        result = self.notes.export('course-a', allowed_notes=['knowledge-a', 'knowledge-b'])
        self.assertEqual({row['note_id'] for row in result['documents']}, {'knowledge-a', 'knowledge-b'})
        self.assertEqual(len(result['documents']), 2)
        self.assertNotIn('note-1', [row['note_id'] for row in result['documents']])

    def test_export_does_not_expand_authorization_on_its_own(self):
        self.commit([self.document(), self.document('knowledge-b', support.article('B模块', 'k-b'))])
        with self.assertRaisesRegex(RepositoryError, 'knowledge_export_denied'):
            self.notes.export('course-a', allowed_notes=['knowledge-a'])

    def test_reference_style_knowledge_link_is_part_of_dependency_closure(self):
        first = self.document(markdown=support.article(extra='[配套][other]\n\n[other]: bilinote://note/knowledge-b#k-b'))
        self.commit([first, self.document('knowledge-b', support.article('B', 'k-b'))])
        exported = self.notes.export('course-a', note_id='knowledge-a', allowed_notes=['knowledge-a', 'knowledge-b'])
        self.assertEqual({row['note_id'] for row in exported['documents']}, {'knowledge-a', 'knowledge-b'})

    def test_numbered_cross_document_reference_requires_atomic_dependent_update(self):
        first = self.document(markdown=support.article(extra='具体见[1.1 B](bilinote://note/knowledge-b#k-b)。'))
        second = self.document('knowledge-b', support.article('B', 'k-b'))
        self.commit([first, second])
        head_a = self.repository.get('knowledge-a')['head']
        head_b = self.repository.get('knowledge-b')['head']
        changed_b = support.article('B', 'k-before', '<a id="k-b"></a>\n### 1.2 概念\n原有知识。')
        with self.assertRaisesRegex(RepositoryError, 'knowledge_reference_changed'):
            self.repository.revise('knowledge-b', changed_b, expected_head=head_b, operation_id='renumber-alone')
        self.assertEqual(self.repository.get('knowledge-b')['head'], head_b)
        first.update(expected_head=head_a, markdown=first['markdown'].replace('[1.1 B]', '[1.2 B]'))
        second.update(expected_head=head_b, markdown=changed_b)
        self.commit([first, second], operation='renumber-together')
        exported = self.notes.export('course-a', allowed_notes=['knowledge-a', 'knowledge-b'])
        self.assertIn('[1.2 B]', next(row['markdown'] for row in exported['documents'] if row['note_id'] == 'knowledge-a'))

    def test_duplicate_and_unicode_reference_definitions_keep_actual_dependency(self):
        body = support.article(extra='[配套][Straße]\n\n[STRASSE]: bilinote://note/knowledge-b#k-b\n[Straße]: https://example.invalid/later')
        self.commit([self.document(markdown=body), self.document('knowledge-b', support.article('B', 'k-b'))])
        exported = self.notes.export('course-a', note_id='knowledge-a', allowed_notes=['knowledge-a', 'knowledge-b'])
        self.assertEqual({row['note_id'] for row in exported['documents']}, {'knowledge-a', 'knowledge-b'})
        with self.assertRaisesRegex(RepositoryError, 'knowledge_export_denied'):
            self.notes.export('course-a', note_id='knowledge-a', allowed_notes=['knowledge-a'])
