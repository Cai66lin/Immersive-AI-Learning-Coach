"""多P视频批量：媒体文件名必须按分P隔离（media_file_key）。"""
import unittest

from app.downloaders.bilibili_downloader import media_file_key

BV = "BV1djAEzNEYL"


class TestMediaFileKey(unittest.TestCase):
    def test_no_p_keeps_video_id(self):
        url = "https://www.bilibili.com/video/BV1djAEzNEYL"
        self.assertEqual(media_file_key(url, BV), BV)

    def test_p1_keeps_video_id(self):
        url = "https://www.bilibili.com/video/BV1djAEzNEYL?p=1"
        self.assertEqual(media_file_key(url, BV), BV)

    def test_p2_appends_suffix(self):
        url = "https://www.bilibili.com/video/BV1djAEzNEYL?p=2"
        self.assertEqual(media_file_key(url, BV), "BV1djAEzNEYL_p2")

    def test_p_with_extra_query_params(self):
        url = (
            "https://www.bilibili.com/video/BV1djAEzNEYL/?spm_id_from=333.788.videopod"
            ".episodes&vd_source=abc123&p=36"
        )
        self.assertEqual(media_file_key(url, BV), "BV1djAEzNEYL_p36")

    def test_tail_p_form(self):
        url = "https://www.bilibili.com/video/BV1djAEzNEYL/p3"
        self.assertEqual(media_file_key(url, BV), "BV1djAEzNEYL_p3")
