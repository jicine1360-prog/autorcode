"""가벼운 의미검색 — 의존성 없는 문자 n-gram BM25 기반 기억 검색.

기존 notes/study 는 '명시 recall'(전체 덤프 또는 주제 키 일치)만 가능했다.
이 모듈은 remember 로 저장한 사실을 n-gram 색인에 올려, memory_search 가
질의와 가장 비슷한 사실을 상위 몇 개만 골라 돌려준다. 지식이 많아져도
컨텍스트를 태우지 않고 필요한 기억만 꺼낼 수 있다.

- 저장: ~/.autorcode/rag.json.<chat> (폰별 분리, AUTORCODE_RAG_DIR 로 경로 변경)
- 스코어: 문자 2·3-gram + 라틴 알파벳 단어의 BM25(IDF·TF). 외부 임베딩 불필요.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from typing import List, Optional

log = logging.getLogger("agent.retrieval")

BASE = "~/.autorcode"
MAX_DOCS = 400
NGRAMS = (2, 3)
_WORD_RE = re.compile(r"[a-z0-9]+")
_K1 = 1.2
_B = 0.75


def _dir() -> str:
    """색인 디렉터리. 우선순위: AUTORCODE_RAG_DIR → 기억 파일(AGENT_MEMORY_FILE)이
    있으면 같은 폴더(테스트·폰 분리 시험에 자동으로 격리) → 기본 ~/.autorcode."""
    override = os.getenv("AUTORCODE_RAG_DIR")
    if override:
        return os.path.expanduser(override)
    mem = os.getenv("AGENT_MEMORY_FILE")
    if mem:
        return os.path.dirname(os.path.expanduser(mem)) or "."
    return os.path.expanduser(BASE)


def _path(chat: object) -> str:
    return os.path.join(_dir(), f"rag.json.{str(chat)}")


def _load(chat: object) -> List[dict]:
    try:
        with open(_path(chat), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(chat: object, docs: List[dict]) -> None:
    p = _path(chat)
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(docs, f, ensure_ascii=False)
    except OSError:
        log.warning("색인 저장 실패 (%s)", p, exc_info=True)


def _terms(text: str) -> List[str]:
    """문자 n-gram(한국어 등) + 라틴 단어(영어/숫자)를 검색 단위로 만든다."""
    t = str(text or "").strip().lower()
    terms: List[str] = []
    for n in NGRAMS:
        if len(t) >= n:
            terms.extend(t[i:i + n] for i in range(len(t) - n + 1))
    terms.extend(_WORD_RE.findall(t))
    return terms


def index(chat: object, text: str) -> None:
    """사실 한 줄을 색인에 추가한다 (같은 문장은 중복 저장하지 않는다)."""
    text = str(text or "").strip()
    if not text:
        return
    docs = _load(chat)
    if any(d.get("text") == text for d in docs):
        return
    docs.append({"text": text, "ts": time.time()})
    if len(docs) > MAX_DOCS:
        docs = docs[-MAX_DOCS:]
    _save(chat, docs)


def clear(chat: object) -> None:
    """해당 폰의 색인 전체 삭제."""
    try:
        if os.path.exists(_path(chat)):
            os.remove(_path(chat))
    except OSError:
        log.debug("색인 삭제 실패", exc_info=True)


def search(chat: object, query: str, top_k: int = 5) -> str:
    """질의와 가장 비슷한 기억 사실을 순위로 돌려준다."""
    q = str(query or "").strip()
    docs = _load(chat)
    if not docs:
        return "[기억 없음] 검색할 기억이 없다. 먼저 remember 로 사실을 저장해 달라."
    if not q:
        return "[오류] 검색어(query)가 비어 있다"
    qterms = _terms(q)
    if not qterms:
        return "[오류] 검색할 내용이 없다"
    k = max(1, int(top_k or 5))
    doc_terms = [_terms(d.get("text", "")) for d in docs]
    avgdl = sum(len(ts) for ts in doc_terms) / max(1, len(docs))
    df: dict = {}
    for ts in doc_terms:
        for term in set(ts):
            df[term] = df.get(term, 0) + 1
    N = len(docs)
    scored: List[tuple] = []
    for i, d in enumerate(docs):
        ts = doc_terms[i]
        if not ts:
            continue
        dl = len(ts)
        score = 0.0
        for term in qterms:
            if term in df:
                idf = math.log(1 + (N - df[term] + 0.5) / (df[term] + 0.5))
                f = ts.count(term)
                denom = f + _K1 * (1 - _B + _B * dl / avgdl)
                score += idf * f / denom
        if score > 0:
            scored.append((score, d))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return "[기억 없음] 질의와 관련된 기억을 찾지 못했다."
    return "\n".join(f"{rank}. {d.get('text', '')}"
                     for rank, (_, d) in enumerate(scored[:k], 1))
