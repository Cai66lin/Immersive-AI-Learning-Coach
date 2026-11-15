import importlib.util
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "app" / "utils" / "note_helper.py"
spec = importlib.util.spec_from_file_location("note_helper", MODULE_PATH)
if spec is None or spec.loader is None:
    raise ImportError("note_helper module spec not found")
note_helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(note_helper)


class TestNoteHelper(unittest.TestCase):
    def test_prepend_source_link_adds_header_at_top(self):
        source_url = "https://www.bilibili.com/video/BV1xx411c7mD"
        markdown = "## 标题\n\n内容"

        result = note_helper.prepend_source_link(markdown, source_url)

        self.assertTrue(result.startswith(f"> 来源链接：{source_url}\n\n"))
        self.assertIn("## 标题", result)

    def test_prepend_source_link_does_not_duplicate_when_header_exists(self):
        source_url = "https://www.youtube.com/watch?v=abc123"
        markdown = f"> 来源链接：{source_url}\n\n## 标题\n\n内容"

        result = note_helper.prepend_source_link(markdown, source_url)

        self.assertEqual(result, markdown)

    def test_replace_content_markers_bilibili_does_not_raise(self):
        # 回归：闭包内曾对外层参数 video_id 重新赋值导致 UnboundLocalError
        result = note_helper.replace_content_markers(
            "见 *Content-[01:02]* 与 *Content-[03:04]*",
            video_id="BV1xx411c7mD_p5",
            platform="bilibili",
        )
        self.assertIn("https://www.bilibili.com/video/BV1xx411c7mD?p=5&t=62", result)
        self.assertIn("https://www.bilibili.com/video/BV1xx411c7mD?p=5&t=184", result)

    def test_replace_content_markers_bilibili_no_page(self):
        result = note_helper.replace_content_markers(
            "见 *Content-[00:15]*",
            video_id="BV1xx411c7mD",
            platform="bilibili",
        )
        self.assertIn("https://www.bilibili.com/video/BV1xx411c7mD&t=15", result)

    def test_replace_content_markers_youtube(self):
        result = note_helper.replace_content_markers(
            "见 *Content-[01:00]*",
            video_id="abc123",
            platform="youtube",
        )
        self.assertIn("https://www.youtube.com/watch?v=abc123&t=60s", result)


if __name__ == "__main__":
    unittest.main()
