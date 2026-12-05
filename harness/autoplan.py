"""autormini 플래너 — 16GB 이하 GPU PC에서 35B급 MoE 를 자동 분산 실행.

감지(GPU/RAM/NVMe) → 모델 선택 → ollama 기동 → 계층 분배(GPU/CPU) 결정 →
파라미터가 박힌 변형 모델(``autormini``) 생성. ollama 가 OpenAI 호환 /v1 을
노출하므로 하네스(harness.llm) 은 그대로 재사용한다.

분산 원리:
- ollama 엔진(llama.cpp)은 계층 단위로 GPU/CPU 에 나눠 올린다 (num_gpu).
- 모델 파일은 mmap 되므로 RAM 에 상주하지 못한 웨이트는 NVMe 에서 페이지인
  된다. 별도 NVMe 오프로드 옵션은 불필요 — 대신 느리다는 걸 plan.notes 로 알린다.
- MoE(A3B) 는 활성 파라미터가 ~3B 라 CPU 쪽 전문가 연산도 실용적 속도가 난다.

환경변수 오버라이드: AUTORMINI_MODEL, AUTORMINI_NUM_GPU, AUTORMINI_CTX,
OLLAMA_HOST (기본 http://127.0.0.1:11434). stdlib 만 쓴다.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").replace("0.0.0.0", "127.0.0.1")
VARIANT = "autormini"

# VRAM 관리 여유 — 데스크톱/드라이버/디스플레이 출력 물량과 KV 캐시 급변분
_VRAM_RESERVE_MIB = 1200
_RAM_FRACTION = 0.6          # 다른 프로그램들 몫을 남기고 쓸 RAM 비율

# 기본 타깃: 35B급 MoE. 활성 파라미터가 작을수록 CPU 분배 속도가 낫다.
# q4_gib 는 Q4_K_M 권장 크기(파라미터당 ~0.58B)의 대략값.
@dataclass
class ModelSpec:
    name: str
    layers: int
    q4_gib: float
    moe: bool = True

CANDIDATES = (
    # Qwen4-35B-A3B (qwen4exp MoE, DSA indexer, NextN) — UD Q4_K_XL 36GB.
    # 41L 실측. Ollama용 pre-tokenizer는 qwen2로 패치된 GGUF에서섭입 필수.
    ModelSpec("qwen4-35b", layers=41, q4_gib=33.6),
    ModelSpec("qwen3.6:35b", layers=48, q4_gib=21.0),
    ModelSpec("qwen3:30b-a3b", layers=48, q4_gib=18.5),
    ModelSpec("gpt-oss:20b", layers=24, q4_gib=13.0),
    ModelSpec("qwen3:8b", layers=36, q4_gib=5.0, moe=False),
    # GPU 없이 내장 그래픽+8GB RAM PC 도 도구 호출 에이전트를 돌리게 하는 최소 단계.
    # qwen3 4B 는 네이티브 function calling 을 지원한다.
    ModelSpec("qwen3:4b", layers=36, q4_gib=2.6, moe=False),
)


# ------------------------------------------------------------------ 하드웨어 감지

@dataclass
class Hardware:
    os_name: str
    gpu_backend: str          # nvidia | rocm | drm | win-fallback | none
    gpu_name: str
    vram_total_mib: int
    vram_used_mib: int
    ram_total_mib: int
    ram_avail_mib: int
    nvme: bool


def detect() -> Hardware:
    gpu_backend, gpu_name, vram_total, vram_used = _detect_gpu()
    ram_total, ram_avail = _detect_ram()
    return Hardware(
        os_name="windows" if os.name == "nt" else "linux",
        gpu_backend=gpu_backend,
        gpu_name=gpu_name or "GPU 없음",
        vram_total_mib=vram_total,
        vram_used_mib=vram_used,
        ram_total_mib=ram_total,
        ram_avail_mib=ram_avail,
        nvme=_detect_nvme(),
    )


def _detect_gpu():
    """nvidia-smi → rocm-smi → DRM(sysfs) → Windows 폴백 순. (backend, 이름, 총량, 사용량)"""
    for probe in (_nvidia_smi, _rocm_smi, _drm_vram, _win_video):
        try:
            got = probe()
        except Exception:
            got = None
        if got and got[2] > 0:
            return got
    return "none", "", 0, 0


def _nvidia_smi():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    r = subprocess.run(
        [exe, "--query-gpu=name,memory.total,memory.used",
         "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=10)
    lines = (r.stdout or "").strip().splitlines()
    if r.returncode != 0 or not lines:
        return None
    # 여러 장이면 ollama 가 계층을 나눠 올린다 — 예산도 전 카드 합산
    cards = []
    for ln in lines:
        f = [x.strip() for x in ln.split(",")]
        if len(f) < 3:
            continue
        cards.append((f[0], int(float(f[1])), int(float(f[2]))))
    if not cards:
        return None
    name = cards[0][0] if len(cards) == 1 else f"{cards[0][0]} ×{len(cards)}"
    return ("nvidia", name,
            sum(t for _, t, _ in cards), sum(u for _, _, u in cards))


def _rocm_smi():
    exe = shutil.which("rocm-smi")
    if not exe:
        return None
    r = subprocess.run([exe, "--showmeminfo", "vram", "--json"],
                       capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        return None
    data = json.loads(r.stdout or "{}")
    total = used = 0
    for card in data.values():
        if not isinstance(card, dict):
            continue
        for k, v in card.items():
            # 멀티 GPU 는 합산 — 한 장만 세면 나머지 카드가 통째로 과소평가된다.
            # 'VRAM Total Used Memory' 는 Used 쪽 키이기도 해서 Total 로 새면 안 된다
            if "VRAM" in k and "Total" in k and "Used" not in k:
                total += int(float(v))
            elif "VRAM" in k and "Used" in k:
                used += int(float(v))
    if not total:
        return None
    return "rocm", "AMD GPU", total >> 20, used >> 20


def _drm_vram():
    """리눅스 AMD/통합 GPU — sysfs. nvidia-smi 가 없는 환경의 폴백."""
    best = None
    for p in glob.glob("/sys/class/drm/card*/device/mem_info_vram_total"):
        try:
            with open(p) as f:
                total = int(f.read().strip())
            used = 0
            up = os.path.join(os.path.dirname(p), "mem_info_vram_used")
            if os.path.exists(up):
                with open(up) as f:
                    used = int(f.read().strip())
        except (OSError, ValueError):
            continue
        if total > 0 and (best is None or total > best[2]):
            best = ("drm", "AMD/내장 GPU", total >> 20, used >> 20)
    return best


def _win_video():
    """Windows 공통 폴백 — 레지스트리 qwMemorySize(4GB 넘는 카드 정확),
    실패 시 Win32_VideoController(32비트 한계). 라데온/내장 그래픽 포함."""
    name, mib = "", 0
    try:
        import winreg
        cls = (r"SYSTEM\CurrentControlSet\Control\Class"
               r"\{4d36e968-e325-11ce-bfc1-08002be10318}")
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls) as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                sub = winreg.EnumKey(root, i)
                if not sub.startswith("0"):
                    continue
                try:
                    with winreg.OpenKey(root, sub) as k:
                        dname, _ = winreg.QueryValueEx(k, "DriverDesc")
                        try:
                            q, _ = winreg.QueryValueEx(k, "qwMemorySize")
                            dmib = int(q) >> 20
                        except OSError:
                            dmib = 0
                except OSError:
                    continue
                if dmib > mib:
                    name, mib = dname, dmib
    except (ImportError, OSError):
        pass
    if mib <= 0:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_VideoController | Sort-Object AdapterRAM "
             "-Descending | Select-Object -First 1 Name,AdapterRAM "
             "| ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=20)
        try:
            d = json.loads(r.stdout or "{}")
            ram = int(d.get("AdapterRAM") or 0)
            if ram > 0:
                name, mib = d.get("Name", ""), ram >> 20
        except (ValueError, TypeError):
            pass
    if mib <= 0:
        return None
    return "win-fallback", name, mib, 0


def _detect_ram():
    if os.name == "nt":
        import ctypes

        class _MSX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong)]

        ms = _MSX(); ms.dwLength = ctypes.sizeof(_MSX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            return ms.ullTotalPhys >> 20, ms.ullAvailPhys >> 20
        return 0, 0
    info = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                k, _, v = line.partition(":")
                if k in ("MemTotal", "MemAvailable"):
                    info[k] = int(v.split()[0])
    except OSError:
        return 0, 0
    return info.get("MemTotal", 0) >> 10, info.get("MemAvailable", 0) >> 10


def _detect_nvme() -> bool:
    if os.name == "nt":
        for cmd in ("Get-PhysicalDisk", "Get-Disk"):
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"{cmd} | Where-Object BusType -eq 'NVMe' | "
                 "Select-Object -First 1 | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=20)
            if (r.returncode == 0 or "DeviceId" in (r.stdout or "")
                    or "FriendlyName" in (r.stdout or "")):
                if (r.stdout or "").strip().startswith("{"):
                    return True
        return False
    return bool(glob.glob("/sys/block/nvme*"))


# ------------------------------------------------------------------ 플래너 (순수 로직)

@dataclass
class Plan:
    model: str
    layers: int
    num_gpu: int
    num_ctx: int
    model_gib: float
    paging: bool                     # RAM 부족분을 NVMe 페이지인으로 감당
    notes: list = field(default_factory=list)
    variant: str = ""
    base_url: str = ""


def _spec_of(model: str) -> Optional[ModelSpec]:
    for s in CANDIDATES:
        if s.name == model:
            return s
    # 카탈로그에 없는 태그 — '35b' 류 크기 힌트로 Q4 크기를 때려 맞춘다.
    lower = model.lower()
    # 이름에 활성 파라미터 표기(-a3b 류)가 있으면 MoE로 본다 — 없으면 조밀 모델 가정
    is_moe = bool(re.search(r"-a\d+(?:\.\d+)?b", lower))
    m = re.search(r"(\d+(?:\.\d+)?)b", lower)
    if m:
        params = float(m.group(1)) * 1e9
        return ModelSpec(model, layers=48, q4_gib=round(params * 0.58 / 2**30, 1),
                         moe=is_moe)
    return ModelSpec(model, layers=48, q4_gib=16.0, moe=is_moe)


def _budget(hw: Hardware):
    """VRAM 예산(MiB, KV 캐시 제외 전)과 RAM 예산(GiB)."""
    vram = max(0, hw.vram_total_mib - hw.vram_used_mib - _VRAM_RESERVE_MIB)
    ram = hw.ram_avail_mib / 1024 * _RAM_FRACTION
    return vram, ram


def plan_for(hw: Hardware, model: str = "", layers: int = 0,
             size_gib: float = 0.0) -> Plan:
    """모델 확정 + 계층 분배 계산. 배치 불가(저장소 없음)면 RuntimeError.

    layers/size_gib 은 /api/show·/api/tags 실측값 — 있으면 이름 힌트 추정
    (48L· 크기 때려맞추기)을 대체한다. heretic-ara(실제 65L)를 48L로 보다
    GPU 오프로드 비율을 그르는 사고의 재발 방지.
    """
    model = model or os.getenv("AUTORMINI_MODEL", "")
    vram_budget_mib, ram_budget_gib = _budget(hw)
    # 이미 Ollama 에 설치된 모델은 배치를 Ollama 가 관리한다 — 상주분이
    # '여유 메모리'를 깎아 자기 자신을 예산에서 거부하는 루프가 된다.
    # 설치된 모델은 총 용량 기준으로 예산을 환산한다.
    installed = bool(model) and _have(HOST, model)
    if installed:
        vram_budget_mib = max(vram_budget_mib,
                              hw.vram_total_mib - _VRAM_RESERVE_MIB)
        ram_budget_gib = max(ram_budget_gib,
                             hw.ram_total_mib / 1024 * _RAM_FRACTION)
    if not model:
        # 자동 선택도 같은 원칙: 이미 설치된 모델은 '여유'가 아니라 총용량
        # 예산으로 본다. 지금 로드된 자기 변형이 여유를 깎는다고 설치된
        # 모델을 못 고르게 하면, 결국 콜드 풀로 새 모델을 끌어오는 자해가
        # 된다 (sehane: warm autormini 덕분에 qwen3:30b-a3b 를 받으러 간 사고).
        cap_vram = (hw.vram_total_mib - _VRAM_RESERVE_MIB) / 1024
        cap_ram = hw.ram_total_mib / 1024 * _RAM_FRACTION
        for spec in CANDIDATES:
            if spec.q4_gib <= cap_vram + cap_ram and _have(HOST, spec.name):
                model = spec.name
                installed = True
                vram_budget_mib = max(vram_budget_mib, cap_vram * 1024)
                ram_budget_gib = max(ram_budget_gib, cap_ram)
                break

    if model:
        spec = _spec_of(model)
        if layers or size_gib:
            spec = replace(spec, layers=layers or spec.layers,
                           q4_gib=size_gib or spec.q4_gib)
        chosen, paging = spec, spec.q4_gib > vram_budget_mib / 1024 + ram_budget_gib
    else:
        chosen, paging = None, False
        for spec in CANDIDATES:
            if spec.q4_gib <= vram_budget_mib / 1024 + ram_budget_gib:
                chosen = spec
                break
        if chosen is None:
            chosen, paging = CANDIDATES[-1], True   # 최소 모델도 안 담기면 페이지인이라도

    notes = []
    if paging:
        # 페이지인은 모델 파일이 놓인 모든 블록디바이스에서 가능 — NVMe 여부가
        # 가능/불가를 가르는 게 아니라 속도를 가른다. 없는 걸 게이트로 쓰지 말 것.
        slow = "" if hw.nvme else " (NVMe 도 없다 — SATA 페이지인은 더 느리다)"
        notes.append("RAM 예산 부족분은 디스크 페이지인으로 감당 — 첫 응답·콜드 전문가는 느리다" + slow)
    if not paging and chosen.moe:
        notes.append("MoE 전문가 웨이트는 RAM, 어텐션·KV 는 GPU 중심으로 배치된다")

    num_ctx = int(os.getenv("AUTORMINI_CTX", "8192") or 8192)
    if num_ctx <= 0:
        num_ctx = 8192
    num_gpu_env = os.getenv("AUTORMINI_NUM_GPU", "")
    if num_gpu_env.isdigit():
        num_gpu = min(int(num_gpu_env), chosen.layers)
    elif installed and chosen.moe:
        # MoE 배치는 Ollama 에게 맡긴다 — 어텐션·KV 는 GPU, 콜드 전문가는
        # CPU mmap 으로 스스로 쪼갠다. num_gpu 를 박으면 전문가 웨이트까지
        # VRAM 에 욱여넣어 로드 자체가 OOM/hang 한다 (sehane 5060Ti×2 실측).
        # None = 변형 모델에 num_gpu 를 쓰지 않는다.
        num_gpu = None
        notes.append("MoE 계층 분배는 Ollama 자동 — 전문가 웨이트는 CPU mmap 으로 빠진다")
    else:
        # KV 캐시 대략치(GiB) — 계층 48·GQA 8 기준 ~2KB/토큰 상한
        kv_gib = num_ctx * 2048 / 2**30
        usable = max(0.0, vram_budget_mib / 1024 - kv_gib)
        num_gpu = int(chosen.layers * min(1.0, usable / chosen.q4_gib))
    if hw.vram_total_mib <= 0:
        num_gpu = 0
        notes.append("GPU 미감지 — 순수 CPU+RAM(mmap) 모드로 실행")
    if num_gpu is not None:
        num_gpu = max(0, min(num_gpu, chosen.layers))

    return Plan(model=chosen.name, layers=chosen.layers, num_gpu=num_gpu,
                num_ctx=num_ctx, model_gib=chosen.q4_gib, paging=paging,
                notes=notes)


def status_line(hw: Hardware, plan: Plan) -> str:
    def gib(mib):
        return f"{mib/1024:.0f}"
    gpu = (f"GPU {gib(hw.vram_total_mib - hw.vram_used_mib)}/"
           f"{gib(hw.vram_total_mib)}G" if hw.vram_total_mib else "GPU —")
    if plan.num_gpu is None:
        split = f"{plan.model} GPU auto(Ollama 분배) {plan.layers}L · "
    else:
        split = (f"{plan.model} GPU{plan.num_gpu}L/"
                 f"CPU{plan.layers - plan.num_gpu}L · ")
    return (split +
            f"{gpu} · RAM {gib(hw.ram_total_mib - hw.ram_avail_mib)}/"
            f"{gib(hw.ram_total_mib)}G · NVMe {'✓' if hw.nvme else '—'}"
            + (" · NVMe페이징" if plan.paging else ""))


# ------------------------------------------------------------------ ollama 오케스트레이션

def _version_ok(host: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(host + "/api/version", timeout=timeout) as r:
            return r.status == 200
    except OSError:
        return False


def ensure_server(host: str = HOST):
    """ollama 데몬 확인, 없으면 띄운다. 반환: (host, 새로 띄웠는지)"""
    if _version_ok(host):
        return host, False
    exe = shutil.which("ollama")
    if not exe:
        raise RuntimeError("ollama 실행 파일이 없다 — https://ollama.com 에서 설치 후 다시")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, **kw)
    for _ in range(60):
        if _version_ok(host):
            return host, True
        time.sleep(0.5)
    raise RuntimeError("ollama 서버 기동 실패 — 'ollama serve' 를 수동으로 띄운 뒤 다시")


def _have(host: str, model: str) -> bool:
    try:
        with urllib.request.urlopen(host + "/api/tags", timeout=5) as r:
            tags = json.load(r)
    except (OSError, ValueError):
        return False
    return any(m.get("name", "").rstrip() == model
               or m.get("name", "").startswith(model + ":")
               for m in tags.get("models", []))


def installed(host: str = HOST) -> list:
    """ollama 에 설치된 모델 [(이름, GiB)] — 큰 순. 조회 실패면 빈 목록."""
    try:
        with urllib.request.urlopen(host + "/api/tags", timeout=5) as r:
            tags = json.load(r)
    except (OSError, ValueError):
        return []
    out = []
    for m in tags.get("models", []):
        name = str(m.get("name", "")).strip()
        if name:
            out.append((name, (m.get("size") or 0) / 2**30))
    out.sort(key=lambda t: -t[1])
    return out


def _layers_of(host: str, model: str) -> int:
    """GGUF 메타의 실레이어 수(block_count). 모르면 0 — 추정치로 버틴다."""
    try:
        req = urllib.request.Request(
            host + "/api/show",
            data=json.dumps({"model": model}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            info = json.load(r).get("model_info") or {}
    except (OSError, ValueError):
        return 0
    for k, v in info.items():
        if k.endswith(".block_count") and isinstance(v, int) and v > 0:
            return v
    return 0


def pull(model: str, host: str, on_line: Callable[[dict], None]):
    """모델 풀 — 진행 줄마다 on_line(status/total/completed dict) 콜백."""
    req = urllib.request.Request(
        host + "/api/pull", data=json.dumps({"name": model}).encode(),
        headers={"Content-Type": "application/json"})
    try:
        resp = urllib.request.urlopen(req, timeout=600)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"pull 요청 거부 ({model}): {_api_error(e)}") from e
    with resp:
        for raw in resp:
            d = json.loads(raw)
            if d.get("error"):
                raise RuntimeError(f"pull 실패: {d['error']}")
            on_line(d)


def _api_error(e: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(e.read()).get("error") or e.reason)
    except (OSError, ValueError):
        return str(e)


def create_variant(base: str, num_gpu: int, num_ctx: int,
                   host: str = HOST, name: str = VARIANT) -> str:
    """파라미터를 박은 변형 모델 생성(재생성 시 교체) — 계층 분배의 실제 적용 지점.

    ollama 0.40+ 는 구조체(from/parameters)만 받고 modelfile 문자열을 무시한다;
    그 이전 버전은 반대다. 두 지정을 순서대로 시도해 양쪽 모두와 붙인다.
    """
    modelfile = f"FROM {base}\n"
    params = {"num_ctx": num_ctx}
    if num_gpu is not None:
        # None = num_gpu 를 박지 않는다 — MoE 를 Ollama 자동 분배에 맡긴다.
        modelfile += f"PARAMETER num_gpu {num_gpu}\n"
        params["num_gpu"] = num_gpu
    modelfile += f"PARAMETER num_ctx {num_ctx}\n"
    attempts = (
        {"model": name, "from": base, "parameters": params},
        {"model": name, "modelfile": modelfile},
    )
    err = ""
    for body in attempts:
        req = urllib.request.Request(
            host + "/api/create",
            data=json.dumps({**body, "stream": False}).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                d = json.load(resp)
        except urllib.error.HTTPError as e:
            err = _api_error(e)
            continue
        except OSError as e:
            err = str(e)
            continue
        if not d.get("error"):
            return name
        err = d["error"]
    raise RuntimeError(f"변형 모델 생성 실패 ({base}): {err}")


def setup(model: str = "", host: str = HOST,
          on_line: Callable[[dict], None] = lambda d: None,
          choose: Optional[Callable[[Hardware, list], str]] = None):
    """전체 흐름: 감지 → 서버 기동 → 모델 확정(선택 시 choose 메뉴) → 풀 → 변형 생성.

    choose 가 있고 model 이 비어 있으면 설치 목록을 골라 넘긴다 — 반환값이
    모델명이면 그 모델, ""면 자동 선택으로 돌아간다.
    """
    hw = detect()
    host, spawned = ensure_server(host)
    models = installed(host)
    if not model and choose is not None:
        model = (choose(hw, models) or "").strip()
    plan = plan_for(hw, model)
    inst_gib = dict(models)
    gib = (inst_gib.get(plan.model) or inst_gib.get(plan.model + ":latest")
           or 0.0)
    if gib:
        # 설치된 모델 — 실제 blob 크기·실제 레이어 수로 배치를 다시 계산한다.
        # 추정 48L 로 num_gpu 를 정하면 65L 모델은 1/3 이 CPU 에 남는다.
        plan = plan_for(hw, plan.model, layers=_layers_of(host, plan.model),
                        size_gib=gib)
    elif not _have(host, plan.model):
        pull(plan.model, host, on_line)
    plan.variant = create_variant(plan.model, plan.num_gpu, plan.num_ctx, host)
    plan.base_url = host + "/v1"
    if spawned:
        plan.notes.append("ollama 데몬이 꺼져 있어 새로 띄웠다")
    warm(plan.variant, host, plan.num_ctx)
    return hw, plan


def warm(model: str, host: str = HOST, num_ctx: int = 8192,
         keep_alive: str = "") -> None:
    """변형을 여기서 다 태워둔다 — 첫 채팅이 콜드 로드(35B MoE 는 5분+)와
    동시에 터지면 agent 의 120초 호출 타임아웃이 먼저 죽는다. 이 함수가
    로드를 setup 안에서 끝내므로 채팅은 항상 웜 모델부터 시작한다.
    로드 대기는 AUTORMINI_LOAD_TIMEOUT(초, 기본 1800)."""
    keep_alive = (keep_alive or os.getenv("AUTORMINI_KEEPALIVE", "60m")
                  or "60m")
    wait = float(os.getenv("AUTORMINI_LOAD_TIMEOUT", "1800") or 1800)
    body = {"model": model,
            "messages": [{"role": "user", "content": "ㅇ"}],
            "stream": False, "keep_alive": keep_alive,
            "options": {"num_ctx": num_ctx, "num_predict": 1}}
    req = urllib.request.Request(
        host + "/api/chat", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=wait):
            pass
    except OSError:
        pass   # 예열 실패로 setup 을 죽이지는 않는다 — 채팅이 다시 시도한다


def _main():
    """실측 진입점 — python -m harness.autoplan. 감지값·예산·후보별 적합을 보여준다."""
    hw = detect()
    print(f"[GPU]   {hw.gpu_name} ({hw.gpu_backend}) · "
          f"VRAM {hw.vram_total_mib / 1024:.1f} GiB"
          + (f", 사용 중 {hw.vram_used_mib / 1024:.1f}" if hw.vram_total_mib else ""))
    print(f"[RAM]   {hw.ram_avail_mib / 1024:.1f} / {hw.ram_total_mib / 1024:.1f} GiB 여유")
    print(f"[NVMe]  {'있음' if hw.nvme else '없음'}   [OS] {hw.os_name}")
    vram_mib, ram_gib = _budget(hw)
    paging = " + NVMe 페이지인" if hw.nvme else ""
    print(f"[예산]  VRAM {vram_mib / 1024:.1f} GiB + RAM {ram_gib:.1f} GiB{paging}")
    try:
        plan = plan_for(hw)
    except RuntimeError as e:
        print(f"[실패]  {e}")
    print()
    for spec in CANDIDATES:
        fit = spec.q4_gib <= vram_mib / 1024 + ram_gib
        mark = "OK " if fit else ("페이지인" if hw.nvme else "초과")
        print(f"  {spec.name:<16} {spec.q4_gib:5.1f} GiB  {mark}")
    print()
    if isinstance(locals().get("plan"), Plan):
        print(status_line(hw, plan))
        for n in plan.notes:
            print(f"  · {n}")


if __name__ == "__main__":
    _main()
