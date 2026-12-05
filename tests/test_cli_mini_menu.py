"""autormini 모델 선택 메뉴 입력 해석 — 번호/모델명/자동 폴백만 검증 (실행 없음)."""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import autoplan, cli  # noqa: E402
from harness.autoplan import Hardware  # noqa: E402


def hw():
    return Hardware(os_name="linux", gpu_backend="nvidia", gpu_name="RTX 5060 Ti",
                    vram_total_mib=16384, vram_used_mib=600,
                    ram_total_mib=32768, ram_avail_mib=24576, nvme=True)


MODELS = [("heretic-ara:latest", 16.1), ("bge-m3:latest", 1.1), ("qwen3:8b", 5.2)]


def choose(raw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        got = cli._mini_menu(hw(), MODELS, read=lambda p: raw)
    return got, out.getvalue()


class MiniMenuTest(unittest.TestCase):
    def setUp(self):
        # 실레이어 조회(/api/show) 없이 추정 배치로 — 기기에 따라 달라지지 않게
        p = mock.patch.object(autoplan, "_layers_of", return_value=0)
        p.start()
        self.addCleanup(p.stop)

    def test_number_picks_installed(self):
        got, txt = choose("1")
        self.assertEqual(got, "heretic-ara:latest")
        self.assertIn("설치됨", txt)

    def test_embedding_models_excluded(self):
        """임베딩 전용은 채팅 불가 — 메뉴에도 나오면 안 된다."""
        _, txt = choose("0")
        self.assertNotIn("bge-m3", txt)

    def test_catalog_candidates_follow_installed(self):
        # 설치 2개 뒤 카탈로그 후보 — 설치된 qwen3:8b 는 중복 제외
        self.assertEqual(choose("2")[0], "qwen3:8b")
        self.assertEqual(choose("3")[0], "qwen4-35b")
        self.assertEqual(choose("4")[0], "qwen3.6:35b")
        self.assertEqual(choose("5")[0], "qwen3:30b-a3b")

    def test_enter_and_zero_auto(self):
        self.assertEqual(choose("")[0], "")
        self.assertEqual(choose("0")[0], "")

    def test_model_name_typed_direct(self):
        self.assertEqual(choose("qwen3:4b")[0], "qwen3:4b")

    def test_out_of_range_or_gibberish_auto(self):
        self.assertEqual(choose("99")[0], "")
        self.assertEqual(choose("banana")[0], "")

    def test_unfit_model_marked(self):
        """VRAM 2GB 기계엔 큰 후보가 '무리' 배제가 아니라 페이지인 배치로 표시된다.
        (NVMe 게이트 해제 후 설계 — 느려도 돌아가는 길을 보여주는 게 우선)"""
        tiny = Hardware(os_name="windows", gpu_backend="nvidia", gpu_name="GT 710",
                        vram_total_mib=2048, vram_used_mib=500,
                        ram_total_mib=8192, ram_avail_mib=5120, nvme=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._mini_menu(tiny, [], read=lambda p: "")
        txt = out.getvalue()
        self.assertIn("페이징", txt)
        self.assertIn("GPU 0L", txt)
        self.assertNotIn("무리", txt)


if __name__ == "__main__":
    unittest.main()
