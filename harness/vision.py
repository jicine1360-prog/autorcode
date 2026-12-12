"""사진 이해(VLM) — 이미지의 내용을 질문과 함께 설명한다.

기본은 로컬 ollama vision 모델(폰 사진이 클라우드로 안 나감):
  AUTORCODE_VISION_BASE_URL (기본 http://127.0.0.1:11434/v1)
  AUTORCODE_VISION_MODEL    (기본 qwen2.5vl:3b)
  AUTORCODE_VISION_KEY      (클라우드 사용 시 Bearer)

테스트는 vision._post 를 스텁으로 교체해 네트워크 없이 돈다.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import urllib.request

log = logging.getLogger("agent.vision")

BASE_URL = "http://127.0.0.1:11434/v1"
MODEL = "qwen2.5vl:3b"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".gif": "image/gif", ".webp": "image/webp"}

TASKS = {
    "text": "이미지에서 보이는 텍스트를 가능한 그대로 추출해줘(줄바꿈 유지).",
    "summary": "이 문서/사진의 핵심을 한국어 3~5문장으로 요약해줘.",
    "translate": "사진 속 텍스트를 {lang}(으)로 번역해줘. 원문 의미와 숫자를 유지.",
    "solve": "이 숙제/문제를 단계별로 풀어주고, 답을 한국어로 짧게 설명해줘.",
    "table": "표/회계/영수증이면 항목을 Markdown 표로 추출해줘.",
}


def _cfg():
    return (os.getenv("AUTORCODE_VISION_BASE_URL", BASE_URL).rstrip("/"),
            os.getenv("AUTORCODE_VISION_MODEL", MODEL),
            os.getenv("AUTORCODE_VISION_KEY", "").strip())


def _post(url: str, payload: dict, key: str, timeout: int):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def question_for(task: str, lang: str = "한국어") -> str:
    t = (task or "text").strip().lower()
    if t not in TASKS:
        return ""
    q = TASKS[t]
    return q.replace("{lang}", (lang or "한국어").strip()) if "{lang}" in q else q


def describe(path: str, question: str = "", timeout: int = 90) -> str:
    """이미지 파일 → VLM 응답 텍스트. 실패는 '[오류] ...' 문자열로 돌려준다."""
    base, model, key = _cfg()
    p = os.path.expanduser(str(path or "").strip())
    if not p:
        return "[오류] 이미지 경로가 비어 있다"
    if not os.path.isfile(p):
        return f"[오류] 파일을 찾지 못했습니다: {p}"
    ext = os.path.splitext(p)[1].lower()
    mime = MIME.get(ext)
    if not mime:
        return f"[오류] 지원하지 않는 이미지 형식: {ext or '(없음)'} (jpg/png/gif/webp)"
    size = os.path.getsize(p)
    if size > MAX_IMAGE_BYTES:
        return f"[오류] 이미지가 큽니다 ({size // 1024 // 1024}MB, 한도 8MB)"
    with open(p, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    text = (question.strip() or "이 사진에 무엇을 보이는 대로 한국어로 설명해줘.")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": text},
            {"type": "image_url",
             "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]}],
        "max_tokens": 1600,  # strata thinking 모델: reasoning 이 토큰을 먼저 소진하면 content 가 null 이 된다
        "temperature": 0.2,
    }
    try:
        data = _post(f"{base}/chat/completions", payload, key, timeout)
    except Exception as e:
        log.warning("VLM 호출 실패 (%s): %s", base, e)
        return (f"[오류] vision 모델 응답 실패: {type(e).__name__}: {str(e)[:120]} "
                f"(AUTORCODE_VISION_MODEL={model!r} 이 ollama 에 설치됐는지 확인)")
    try:
        msg = data["choices"][0]["message"]
        content = msg.get("content")
        if isinstance(content, str) and not content.strip():
            # thinking 모델이 reasoning 에서 토큰을 다 쓴 경우 — reasoning 마지막 문장을 회수
            content = (msg.get("reasoning_content") or "").strip()
    except (KeyError, IndexError, TypeError):
        return f"[오류] 응답 형식 이상: {json.dumps(data, ensure_ascii=False)[:200]}"
    if isinstance(content, list):  # 일부 서버는 파트 배열로 준다
        content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    content = (content or "").strip()
    return content or "[오류] 빈 응답"
