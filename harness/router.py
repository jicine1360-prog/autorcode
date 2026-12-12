"""모델 라우터 — 요청 난이도를 점수화해 fast/smart 티어를 선택.

기존 단순 키워드 개수 비교를 보강해, '왜/어떻게/설명/고도화' 같은 강한 사고
신호·문장 구조·길이까지 합산한다. 덕분에 복잡한 작업이 fast 티어로 빠지지
않게 된다 (smart 티어를 더 큰 모델로 확장할 때 지능 손실을 줄이는 지점).

프로덕션 확장 훅:
- 점수 대신 임베딩/의도분류기 사용 가능
- LLM 저지판(judge)으로 라우팅을 검증하는 2차 라우트 추가 가능
"""
import logging

log = logging.getLogger("agent.router")

_SMART = [
    "분석", "리팩", "디버그", "버그", "설계", "아키텍처", "구현", "최적화",
    "마이그레이션", "성능", "테스트", "여러 파일", "원인", "왜", "구조",
    "refactor", "debug", "analyz", "implement", "design", "optimiz",
    "architecture", "migrat", "investigat",
]
# 강신호 — 한 번만 언급돼도 smart 가중치를 크게 끌어올린다.
_SMART_STRONG = [
    "왜", "어떻게", "설명", "이유", "고도화", "개선", "검증", "비교", "평가",
    "전략", "계획", "복잡", "자세히", "상세", "단계", "진단", "조사", "수정",
    "refactor", "debug", "design", "implement", "analy", "why", "how",
]
_FAST = [
    "ls", "목록", "리스트", "실행", "읽어", "읽기", "생성", "만들", "쓰",
    "작성", "삭제", "hello", "인사", "시간", "날짜", "touch", "echo", "cat",
    "show", "run",
]


def _structural_score(t: str) -> int:
    """다단계 의도 신호 — 연결·순서 어구, 구분자, 세부 조건의 수."""
    s = 0
    for kw in ("먼저", "그다음", "그 다음", "그리고", "이어서", "또한", "후에",
               "마지막으로", "먼저", "우선", "순서", "단계"):
        s += t.count(kw)
    s += min(2, t.count("."))
    s += min(2, t.count(","))
    s += min(2, t.count("\n"))
    s += t.count("?")
    return s


def route(task: str) -> tuple:
    """(tier, reason) 반환. tier 는 'fast' 또는 'smart'."""
    t = (task or "").lower()
    smart = 0
    fast = 0
    for k in _SMART:
        smart += t.count(k)
    for k in _SMART_STRONG:
        smart += 2 * t.count(k)
    for k in _FAST:
        fast += 2 * t.count(k)
    n = len(t.strip())
    if n >= 80:
        smart += 3
    elif n >= 40:
        smart += 1
    smart += _structural_score(t)
    if smart > fast:
        tier = "smart"
    elif fast > smart:
        tier = "fast"
    else:
        # 애매하면 짧은 단발 조회는 저비용, 장문·질문형은 지능 우선.
        tier = "smart" if (n >= 40 or "?" in t) else "fast"
    reason = f"smart={smart} fast={fast} → {tier}"
    log.info("라우팅: %s", reason)
    return tier, reason
