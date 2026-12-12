"""tgmcp(omp→폰 MCP 브리지) 테스트 — 전송 가드와 프로토콜 골격.

핵심 불변: 허용 목록 밖 chat 으로는 전송하지 않는다(fail-closed),
설정 소스 우선순위(env 파일 > bot.json > telegram.json)가 지켜진다.
tg_send 는 스텁으로 대체해 실제 텔레그램 트래픽을 내지 않는다.
"""
import json
import os
import tempfile
import unittest

from harness import tgmcp


class _Stubbed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env_path = os.path.join(self.tmp.name, "bot.env")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("AGENTUPBOT_TOKEN=TESTTOKEN\nAGENTUPBOT_CHAT=111,222\n")
        self._old = (tgmcp.BOT_ENV, tgmcp.BOT_JSON, tgmcp.TG_JSON, tgmcp.tg_send)
        self._old_env = {k: os.environ.pop(k, None) for k in
                         ("AGENTUPBOT_TOKEN", "AUTORCODE_BOT_TOKEN",
                          "AGENTUPBOT_CHATS", "AGENTUPBOT_CHAT")}
        tgmcp.BOT_ENV = env_path
        tgmcp.BOT_JSON = os.path.join(self.tmp.name, "missing.json")
        tgmcp.TG_JSON = os.path.join(self.tmp.name, "missing.json")
        self.sent = []
        tgmcp.tg_send = lambda token, api, chat, text: (
            self.sent.append((token, chat, text)), "sent")[1]

    def tearDown(self):
        tgmcp.BOT_ENV, tgmcp.BOT_JSON, tgmcp.TG_JSON, tgmcp.tg_send = self._old
        for k, v in self._old_env.items():
            if v is not None:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_send_to_owner_default(self):
        out = tgmcp.call_tool("send_message", {"text": "hello"})
        self.assertEqual(out, "sent")
        self.assertEqual(self.sent, [("TESTTOKEN", 111, "hello")])

    def test_send_to_allowed_chat(self):
        out = tgmcp.call_tool("send_message", {"text": "hi", "chat_id": 222})
        self.assertEqual(out, "sent")
        self.assertEqual(self.sent[0][1], 222)

    def test_foreign_chat_rejected(self):
        out = tgmcp.call_tool("send_message", {"text": "hi", "chat_id": 999})
        self.assertIn("거부", out)
        self.assertEqual(self.sent, [])

    def test_report_sends_status(self):
        out = tgmcp.call_tool("send_report", {})
        self.assertEqual(out, "sent")
        self.assertIn("autorcode", self.sent[0][2])

    def test_no_config_fails_closed(self):
        tgmcp.BOT_ENV = os.path.join(self.tmp.name, "missing.env")
        out = tgmcp.call_tool("send_message", {"text": "hi"})
        self.assertIn("오류", out)
        self.assertEqual(self.sent, [])


class ProtocolTest(unittest.TestCase):
    def test_tools_list_shape(self):
        names = {t["name"] for t in tgmcp.TOOLS}
        self.assertEqual(names, {"send_message", "server_status", "send_report"})
        for t in tgmcp.TOOLS:
            json.dumps(t["inputSchema"])  # 직렬화 가능 = 유효 스키마 구조

    def test_initialize_and_unknown_method(self):
        import subprocess
        p = subprocess.run([os.sys.executable, tgmcp.__file__],
                           input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                             "params": {"protocolVersion": "2024-11-05",
                                                        "capabilities": {}}}) + "\n"
                                 + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "bogus"}) + "\n",
                           capture_output=True, text=True, timeout=30)
        lines = [json.loads(l) for l in p.stdout.splitlines() if l.strip()]
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "autorcode-telegram")
        self.assertEqual(lines[0]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(lines[1]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
