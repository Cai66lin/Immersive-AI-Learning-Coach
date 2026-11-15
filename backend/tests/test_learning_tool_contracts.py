"""核对教学工具职责与SDK文件工具衔接，机械维护不改正文。"""
import unittest
import tempfile
from pathlib import Path
from jsonschema import Draft202012Validator
from agent.tools import KNOWN_TOOL_NAMES, tools_for, note_finish_tool
from bilinote_runtime.note_repository.knowledge_markdown import maintain_structure
from bilinote_runtime.note_repository.contracts import RepositoryError


class ContractTests(unittest.TestCase):
    def test_invalid_file_runtime_does_not_prevent_teaching_service_initialization(self):
        from agent.settings import Settings
        settings = Settings.__new__(Settings)
        with tempfile.TemporaryDirectory() as folder:
            settings.mcp_path = Path(folder) / 'mcp-runtime.json'
            settings.mcp_path.write_text('{invalid', encoding='utf-8')
            self.assertIsNone(settings.mcp_config())

    def test_sixteen_business_tools_have_valid_schemas_and_no_finished_document_arguments(self):
        self.assertEqual(len(KNOWN_TOOL_NAMES), 16)
        for operation in ('guide', 'analyse', 'route', 'teach'):
            for tool in tools_for(operation, {'enabled': True, 'web': True, 'memory': True, 'transcript': True}):
                schema = tool['function']['parameters']
                Draft202012Validator.check_schema(schema)
                if tool['function']['name'] in ('collect_summary', 'complete_unit'):
                    self.assertNotIn('documents', schema['properties'])
        self.assertNotIn('documents', note_finish_tool()['function']['parameters']['properties'])

    def test_numbering_toc_and_links_follow_the_explicit_tree_and_keep_code(self):
        body = '# 知识\n\n## 目录\n\n## 3 章节\n\n<a id="k-a"></a>\n### 3.1 `Read Timeout`\n\n原文限定。\n\n```md\n#### 示例原文\n```\n\n[3.1 概念](#k-a)\n'
        result = maintain_structure(body, seed='synthetic')
        self.assertIn('### 1.1 `Read Timeout`', result['markdown'])
        self.assertIn('[1.1 概念](#k-a)', result['markdown'])
        self.assertIn('```md\n#### 示例原文\n```', result['markdown'])
        self.assertIn('原文限定。', result['markdown'])

    def test_missing_number_uses_known_anchor_but_unknown_relationship_is_held(self):
        original = '# 知识\n\n## 1 章节\n<a id="k-a"></a>\n### 1.1 名称\n正文。\n'
        result = maintain_structure(original.replace('### 1.1', '###'), previous=original)
        self.assertIn('### 1.1 名称', result['markdown'])
        with self.assertRaises(RepositoryError):
            maintain_structure('# 知识\n\n## 1 章节\n\n### 新增知识\n正文。\n')
