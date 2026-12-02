"""autoplan 플래너 순수 로직 테스트 — 감지/서버 통신 없이 plan 계산만 검증."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.autoplan import (  # noqa: E402
    CANDIDATES, Hardware, ModelSpec, Plan, _spec_of, plan_for, status_line,
)


def hw(vram=16384, vram_used=600, ram=32768, ram_avail=24576,
       nvme=True, name="RTX 5060"):
    return Hardware(os_name="windows", gpu_backend="nvidia", gpu_name=name,
                    vram_total_mib=vram, vram_used_mib=vram_used,
                    ram_total_mib=ram, ram_avail_mib=ram_avail, nvme=nvme)


class PlanTest(unittest.TestCase):
    def test_16g_gpu_32g_ram_picks_35b_moe(self):
        """16GB GPU + 32GB RAM + NVMe → 35B MoE 기본 선택, 전문가는 RAM 쪽."""
        p = plan_for(hw())
        self.assertEqual(p.model, "qwen3.6:35b")
        self.assertFalse(p.paging)
        self.assertTrue(0 < p.num_gpu < p.layers)
        # VRAM 예산(~14.5GiB)에 맞춘 계층 수 — 전부 GPU에 못 올린다
        self.assertLessEqual(p.num_gpu * p.model_gib / p.layers, 14.5)

    def test_no_nvme_small_ram_picks_smaller(self):
        """NVMe 없이 RAM 예산이 부족하면 더 작은 후보로 폴백."""
        p = plan_for(hw(vram=8192, ram=16384, ram_avail=8192, nvme=False))
        self.assertLess(p.model_gib,
                        (8192 - 600 - 1200) / 1024 + 8192 / 1024 * 0.6 + 0.01)

    def test_no_nvme_no_fit_raises(self):
        """아무 후보도 안 담기고 NVMe 도 없으면 명확히 실패 (4B 도 안 담는 극단 구성)."""
        with self.assertRaises(RuntimeError):
            plan_for(hw(vram=0, ram=8192, ram_avail=3000, nvme=False))

    def test_gpu_free_8gb_ram_picks_4b(self):
        """GPU 없이 8GB RAM PC → qwen3:4b 로 폴백 — 도구 호출 에이전트는 그대로."""
        p = plan_for(hw(vram=0, ram=8192, ram_avail=6144, nvme=False))
        self.assertEqual(p.model, "qwen3:4b")
        self.assertEqual(p.num_gpu, 0)
        self.assertFalse(p.paging)

    def test_nvme_paging_allows_big_model(self):
        """NVMe 있으면 예산 초과분을 페이지인으로 감당 — 단, 느리다고 알린다."""
        p = plan_for(hw(vram=0, ram=8192, ram_avail=3000), "qwen3.6:35b")
        self.assertEqual(p.model, "qwen3.6:35b")
        self.assertTrue(p.paging)
        self.assertTrue(any("NVMe" in n or "페이지인" in n for n in p.notes))

    def test_nvme_auto_pick_falls_to_smallest_when_none_fits(self):
        """자동 선택인데 아무 후보도 예산에 안 들면 최소 모델 + 페이지인."""
        p = plan_for(hw(vram=0, ram=8192, ram_avail=3000))
        self.assertEqual(p.model, "qwen3:4b")
        self.assertTrue(p.paging)

    def test_requested_model_respected(self):
        p = plan_for(hw(), "qwen3.6:35b")
        self.assertEqual(p.model, "qwen3.6:35b")

    def test_requested_oversize_without_nvme_raises(self):
        with self.assertRaises(RuntimeError):
            plan_for(hw(vram=4096, ram=8192, ram_avail=2000, nvme=False),
                     "qwen3.6:35b")

    def test_num_gpu_env_override(self):
        with mock.patch.dict(os.environ, {"AUTORMINI_NUM_GPU": "10"}):
            p = plan_for(hw())
        self.assertEqual(p.num_gpu, 10)

    def test_num_gpu_env_clamped_to_layers(self):
        with mock.patch.dict(os.environ, {"AUTORMINI_NUM_GPU": "999"}):
            p = plan_for(hw())
        self.assertEqual(p.num_gpu, p.layers)

    def test_ctx_env(self):
        with mock.patch.dict(os.environ, {"AUTORMINI_CTX": "4096"}):
            p = plan_for(hw())
        self.assertEqual(p.num_ctx, 4096)

    def test_no_gpu_pure_cpu(self):
        p = plan_for(hw(vram=0, ram=65536, ram_avail=49152))
        self.assertEqual(p.num_gpu, 0)
        self.assertTrue(any("CPU" in n for n in p.notes))

    def test_unknown_tag_size_estimated(self):
        s = _spec_of("some-model:35b")
        self.assertIsInstance(s, ModelSpec)
        self.assertGreater(s.q4_gib, 15)     # 35B × 0.58B/param ≈ 19GiB
        self.assertLess(s.q4_gib, 25)

    def test_status_line_has_layout(self):
        line = status_line(hw(), plan_for(hw(), "qwen3.6:35b"))
        for token in ("qwen3.6:35b", "GPU", "RAM", "NVMe ✓"):
            self.assertIn(token, line)

    def test_default_candidate_is_35b(self):
        """기본 타깃은 35B급 MoE — 후보 목록의 첫 항목."""
        self.assertEqual(CANDIDATES[0].name, "qwen3.6:35b")
        self.assertTrue(CANDIDATES[0].moe)


if __name__ == "__main__":
    unittest.main()
