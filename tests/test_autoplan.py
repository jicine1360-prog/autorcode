"""autoplan 플래너 순수 로직 테스트 — 감지/서버 통신 없이 plan 계산만 검증."""
import io
import json
import os
import subprocess
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import autoplan  # noqa: E402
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

    def test_no_nvme_extreme_still_pages(self):
        """NVMe 없고 예산 초과라도 실패시키지 않는다 — 최소 모델로 페이지인.
        (NVMe 게이트 해제: 대표님 지시 — 없는 저장소를 전제하면 안 된다)"""
        p = plan_for(hw(vram=0, ram=8192, ram_avail=3000, nvme=False))
        self.assertEqual(p.model, "qwen3:4b")
        self.assertTrue(p.paging)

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

    def test_requested_oversize_without_nvme_pages(self):
        """NVMe 없이 큰 모델 지정 → 실패가 아니라 페이지인으로 감 (SATA 경고만 붙음).
        ( sehane 실측: NVMe 없어도 RAM 페이지인으로 8.24 tok/s 서빙 성공)"""
        p = plan_for(hw(vram=4096, ram=8192, ram_avail=2000, nvme=False),
                     "qwen3.6:35b")
        self.assertTrue(p.paging)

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

    def test_live_meta_replaces_estimates(self):
        # heretic-ara 사고: 추정 48L 로 num_gpu 를 주면 실레이어 65 중
        # 1/3 이 CPU 에 남아 첫 응답이 100초를 먹는다. 실측이 들어오면 그 기준.
        h = hw(vram=8192, ram=32768, ram_avail=16384)
        p48 = plan_for(h, "heretic-ara:latest")
        p65 = plan_for(h, "heretic-ara:latest", layers=65, size_gib=16.0)
        self.assertEqual((p48.layers, p48.num_gpu), (48, p48.num_gpu))
        self.assertEqual(p65.layers, 65)
        self.assertEqual(p65.model_gib, 16.0)
        self.assertGreater(p65.num_gpu, p48.num_gpu)   # 같은 예산, 레이어 기준이 정확해짐
        self.assertLess(p65.num_gpu, 65)               # 8G VRAM 에 65L 전부 못 들어간다

    def test_status_line_has_layout(self):
        line = status_line(hw(), plan_for(hw(), "qwen3.6:35b"))
        for token in ("qwen3.6:35b", "GPU", "RAM", "NVMe ✓"):
            self.assertIn(token, line)

    def test_default_candidate_is_moe(self):
        """기본 타깃은 최신 35B급 MoE — 후보 목록의 첫 항목."""
        self.assertEqual(CANDIDATES[0].name, "qwen4-35b")
        self.assertTrue(CANDIDATES[0].moe)


class GpuDetectTest(unittest.TestCase):
    """감지는 합산 — 5060Ti 두 장에서 한 장만 세면 1/3 이 억지로 CPU 에 간다."""

    def _fake_run(self, stdout):
        return mock.patch.object(
            autoplan.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout, ""))

    def test_two_nvidia_cards_summed(self):
        with mock.patch.object(autoplan.shutil, "which",
                               return_value="/usr/bin/nvidia-smi"), \
             self._fake_run("NVIDIA GeForce RTX 5060 Ti, 16384, 5046\n"
                            "NVIDIA GeForce RTX 5060 Ti, 16384, 5421\n"):
            backend, name, total, used = autoplan._nvidia_smi()
        self.assertEqual(backend, "nvidia")
        self.assertEqual((total, used), (32768, 10467))
        self.assertIn("×2", name)

    def test_single_nvidia_card_plain(self):
        with mock.patch.object(autoplan.shutil, "which",
                               return_value="/usr/bin/nvidia-smi"), \
             self._fake_run("NVIDIA GeForce RTX 4060, 8192, 800\n"):
            _, name, total, used = autoplan._nvidia_smi()
        self.assertEqual((total, used), (8192, 800))
        self.assertNotIn("×", name)

    def test_two_rocm_cards_summed(self):
        payload = {"card0": {"VRAM Total Memory (B)": 16 * 2**30,
                             "VRAM Total Used Memory (B)": 2**30},
                   "card1": {"VRAM Total Memory (B)": 16 * 2**30,
                             "VRAM Total Used Memory (B)": 2 * 2**30}}
        with mock.patch.object(autoplan.shutil, "which",
                               return_value="/usr/bin/rocm-smi"), \
             self._fake_run(json.dumps(payload)):
            backend, _, total, used = autoplan._rocm_smi()
        self.assertEqual(backend, "rocm")
        self.assertEqual((total, used), (32768, 3072))


class InstalledTest(unittest.TestCase):
    def _tags(self, payload):
        fake = mock.MagicMock()
        fake.__enter__ = mock.MagicMock(return_value=fake)
        fake.__exit__ = mock.MagicMock(return_value=False)
        fake.read.return_value = json.dumps(payload).encode()
        return fake

    def test_sorted_desc_blank_skipped(self):
        payload = {"models": [
            {"name": "qwen3:8b", "size": 5 * 2**30},
            {"name": "heretic-ara:latest", "size": 16 * 2**30},
            {"name": "  ", "size": 9}]}
        with mock.patch("urllib.request.urlopen", return_value=self._tags(payload)):
            got = autoplan.installed()
        self.assertEqual([n for n, _ in got], ["heretic-ara:latest", "qwen3:8b"])
        self.assertAlmostEqual(got[0][1], 16.0)

    def test_failure_returns_empty(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError):
            self.assertEqual(autoplan.installed(), [])


class SetupChooseTest(unittest.TestCase):
    """setup 의 choose 메뉴 훅 — 서버 통신 없이 목으로 연결만 검증."""

    def setUp(self):
        self.hw = hw()
        for p in (
            mock.patch.object(autoplan, "detect", return_value=self.hw),
            mock.patch.object(autoplan, "ensure_server",
                              return_value=("http://127.0.0.1:11434", False)),
            mock.patch.object(autoplan, "installed",
                              return_value=[("qwen3:8b", 5.2), ("qwen3:4b", 2.6)]),
            mock.patch.object(autoplan, "_have", return_value=True),
            mock.patch.object(autoplan, "_layers_of", return_value=0),
            mock.patch.object(autoplan, "create_variant", return_value="autormini"),
        ):
            p.start()
            self.addCleanup(p.stop)
        saved = os.environ.pop("AUTORMINI_MODEL", None)
        self.addCleanup(lambda: saved is not None
                        and os.environ.__setitem__("AUTORMINI_MODEL", saved))

    def test_choose_selects_installed_model(self):
        seen = {}

        def choose(h, models):
            seen["hw"], seen["models"] = h, models
            return "qwen3:8b"

        _, p = autoplan.setup(choose=choose)
        self.assertEqual(p.model, "qwen3:8b")
        self.assertIs(seen["hw"], self.hw)
        self.assertEqual(seen["models"][0][0], "qwen3:8b")

    def test_choose_empty_falls_back_auto(self):
        _, p = autoplan.setup(choose=lambda h, m: "")
        # 설치 우선(auto): 목 기준 총 예산 내 최대 설치모델 qwen4-35b
        self.assertEqual(p.model, "qwen4-35b")

    def test_choose_not_called_when_model_given(self):
        def boom(h, m):
            raise AssertionError("model 이 있으면 choose 는 호출되지 않는다")

        _, p = autoplan.setup(model="qwen3:4b", choose=boom)
        self.assertEqual(p.model, "qwen3:4b")

    def test_no_choose_keeps_auto(self):
        _, p = autoplan.setup()
        self.assertEqual(p.model, "qwen4-35b")

    def test_installed_replanned_with_live_meta(self):
        # 설치 모델은 실측 blob·실레이어로 배치 재계산 — heretic-ara 사고 재발 방지
        with mock.patch.object(
                autoplan, "installed",
                return_value=[("heretic-ara:latest", 16.0)]), \
             mock.patch.object(autoplan, "_layers_of", return_value=65):
            _, p = autoplan.setup(choose=lambda h, m: "heretic-ara:latest")
        self.assertEqual(p.model, "heretic-ara:latest")
        self.assertEqual(p.layers, 65)
        self.assertEqual(p.model_gib, 16.0)


class LayersOfTest(unittest.TestCase):
    @staticmethod
    def _resp(payload):
        m = mock.MagicMock()
        m.__enter__ = mock.MagicMock(return_value=m)
        m.__exit__ = mock.MagicMock(return_value=False)
        m.read.return_value = json.dumps(payload).encode()
        return m

    def test_block_count_found(self):
        r = self._resp({"model_info": {"general.architecture": "qwen35",
                                       "qwen35.block_count": 65}})
        with mock.patch("urllib.request.urlopen", return_value=r):
            self.assertEqual(autoplan._layers_of("http://h", "x"), 65)

    def test_missing_meta_or_dead_server_is_zero(self):
        with mock.patch("urllib.request.urlopen",
                        return_value=self._resp({"model_info": {}})):
            self.assertEqual(autoplan._layers_of("http://h", "x"), 0)
        with mock.patch("urllib.request.urlopen", side_effect=OSError):
            self.assertEqual(autoplan._layers_of("http://h", "x"), 0)


class CreateVariantTest(unittest.TestCase):
    """0.40+ 구조체 / 이전 버전 modelfile — 둘 다 시도하는 생성 경로."""

    def _reject(self, msg):
        return urllib.error.HTTPError(
            "http://x", 400, "Bad Request", {},
            io.BytesIO(json.dumps({"error": msg}).encode()))

    def test_new_form_then_modelfile_fallback(self):
        bodies = []
        ok = mock.MagicMock()
        ok.__enter__ = mock.MagicMock(return_value=ok)
        ok.__exit__ = mock.MagicMock(return_value=False)
        ok.read.return_value = b'{"status":"success"}'

        def fake(req, timeout=None):
            bodies.append(json.loads(req.data))
            if "modelfile" not in bodies[-1]:
                raise self._reject("neither 'from' or 'files' was specified")
            return ok

        with mock.patch("urllib.request.urlopen", side_effect=fake):
            autoplan.create_variant("qwen3:8b", 10, 8192)
        self.assertEqual(bodies[0]["from"], "qwen3:8b")
        self.assertEqual(bodies[0]["parameters"],
                         {"num_gpu": 10, "num_ctx": 8192})
        self.assertIn("FROM qwen3:8b", bodies[1]["modelfile"])

    def test_both_forms_fail_raises_runtime(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=lambda req, timeout=None:
                        self._reject("boom")):
            with self.assertRaises(RuntimeError) as cm:
                autoplan.create_variant("x:1", 1, 1)
        self.assertIn("boom", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
