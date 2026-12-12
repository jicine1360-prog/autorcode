#!/usr/bin/env python3
"""omp 코딩 하네스 → 폰 역방향 브리지 — 텔레그램 전송 MCP 서버(stdio).

omp 가 ~/.omp/agent/mcp.json 으로 이 서버를 붙이면 세션에서 폰으로
알림·서버 상태를 보낼 수 있다. sendMessage 만 쓰므로 봇 폴러(getUpdates)와
409 충돌이 없다. 허용된 가족 chat 밖으로는 전송하지 않는다(fail-closed).

설정 소스는 봇과 동일: env(AGENTUPBOT_*) → ~/.autorcode/bot.env →
bot.json → telegram.json. 토큰은 설정파일에 적지 않고 런타임에 읽는다.

프로토콜: MCP stdio(newline-delimited JSON-RPC), stdlib 전용.
"""
import json
import os
import sys

BOT_ENV = os.path.expanduser("~/.autorcode/bot.env")
BOT_JSON = os.path.expanduser("~/.autorcode/bot.json")
TG_JSON = os.path.expanduser("~/.autorcode/telegram.json")
API_BASE = os.getenv("AUTORCODE_TELEGRAM_API", "https://api.telegram.org")
_TEXT_LIMIT = 3900


def _env_file(path: str) -> dict:
    """systemd EnvironmentFile(KEY=VALUE, 주석·따옴표 허용) 파싱."""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip("\"'")
    except OSError:
        pass
    return out


def _chats(raw: str) -> list:
    ids = []
    for part in str(raw or "").replace(",", " ").split():
        try:
            ids.append(int(part))
        except ValueError:
            continue
    return ids


def load_conf():
    """(token, allowed_chats, api_base). 없으면 (None, [], base) — 호출 거부."""
    env = _env_file(BOT_ENV)
    token = (os.getenv("AGENTUPBOT_TOKEN") or os.getenv("AUTORCODE_BOT_TOKEN")
             or env.get("AGENTUPBOT_TOKEN") or "").strip()
    chats = _chats(os.getenv("AGENTUPBOT_CHATS") or os.getenv("AGENTUPBOT_CHAT")
                   or env.get("AGENTUPBOT_CHATS") or env.get("AGENTUPBOT_CHAT"))
    if not token or not chats:
        try:
            d = json.load(open(BOT_JSON, encoding="utf-8"))
            token = token or str(d.get("token") or "")
            chats = chats or _chats(d.get("allowed") or d.get("chat"))
        except (OSError, ValueError):
            pass
    if not token or not chats:
        try:
            d = json.load(open(TG_JSON, encoding="utf-8"))
            token = token or str(d.get("token") or "")
            chats = chats or _chats(d.get("chat"))
        except (OSError, ValueError):
            pass
    return token, chats, API_BASE.rstrip("/")


def tg_send(token: str, api_base: str, chat_id: int, text: str) -> str:
    """sendMessage 1회. 'sent' 또는 오류 문자열. 폴링과 무관해서 409 없음."""
    import urllib.request
    body = json.dumps({
        "chat_id": chat_id,
        "text": text[:_TEXT_LIMIT],
        "disable_web_page_preview": True,
    }).encode()
    req = urllib.request.Request(
        f"{api_base}/bot{token}/sendMessage", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read() or b"{}")
        if data.get("ok"):
            return "sent"
        return f"전송 거부: {data.get('description', '실패')}"
    except Exception as e:
        return f"전송 실패: {type(e).__name__}: {e}"


def server_status() -> str:
    """harness.telegram.collect_status 재사용 — 상태 서술의 단일 진실원."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from harness import telegram
    return telegram.collect_status()


TOOLS = [
    {"name": "send_message",
     "description": "허용된 가족 텔레그램 chat로 메시지 전송. chat_id 생략 시 주인(첫 허용) 폰. 작업 완료 알림·질문 등에 사용. 허용 목록 밖 chat_id는 거부된다",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "보낼 본문(3900자 초과 시 잘림)"},
         "chat_id": {"type": "integer", "description": "생략 시 주인 chat"}},
         "required": ["text"]}},
    {"name": "server_status",
     "description": "서버 상태 요약을 텍스트로 조회만 한다(전송 안 함): 디스크/메모리/GPU/ollama/오류로그",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "send_report",
     "description": "서버 상태 요약을 폰으로 전송한다",
     "inputSchema": {"type": "object", "properties": {
         "chat_id": {"type": "integer", "description": "생략 시 주인 chat"}}}},
]


def call_tool(name: str, args: dict) -> str:
    token, chats, api = load_conf()
    if not token or not chats:
        return "[오류] 봇 토큰/허용 chat 을 어디서도 찾지 못함 (bot.env/bot.json/telegram.json)"
    if name == "server_status":
        return server_status()
    if name in ("send_message", "send_report"):
        cid = int(args.get("chat_id") or chats[0])
        if cid not in chats:
            return f"[거부] 허용되지 않은 chat {cid} — 허용 목록: {chats}"
        text = str(args.get("text") or "").strip() if name == "send_message" else server_status()
        if name == "send_message" and not text:
            return "[오류] text 필수"
        return tg_send(token, api, cid, text)
    return f"[오류] 알 수 없는 도구: {name}"


# -- MCP stdio(JSON-RPC line-delimited) -------------------------------------

def _reply(rid, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": rid}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        method, rid = req.get("method"), req.get("id")
        params = req.get("params") or {}
        if method == "initialize":
            _reply(rid, {
                "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "autorcode-telegram", "version": "1.0"}})
        elif method == "ping":
            _reply(rid, {})
        elif method == "tools/list":
            _reply(rid, {"tools": TOOLS})
        elif method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            try:
                out = call_tool(name, args if isinstance(args, dict) else {})
            except Exception as e:
                out = f"[오류] {type(e).__name__}: {e}"
            _reply(rid, {"content": [{"type": "text", "text": out}],
                         "isError": out.startswith(("[오류]", "[거부]", "전송"))})
        elif rid is not None:
            _reply(rid, error={"code": -32601, "message": f"unknown method: {method}"})
        # notifications(initialized 등)은 응답 없음
    return 0


if __name__ == "__main__":
    sys.exit(main())
