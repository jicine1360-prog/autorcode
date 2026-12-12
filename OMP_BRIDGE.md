# 봇 ↔ omp 하네스 연결 메뉴얼

`autorcode` 폰비서(텔레그램)와 omp 코딩 하네스를 양방향으로 잇는 방법.

## 1. 폰 → PC (작업 위임)

### 자동 위임
봇에 평범한 텍스트로 요청하면 비서 에이전트가 PC 작업(코드 작성·수정·repo 조사·빌드 등)을
감지해 `omp_harness` 도구로 omp에 넘긴다. 답변은 봇이 받아서 폰으로 회신.

### 직접 지시
```
/omp ~/proj 빌드 오류 고쳐줘
```
에이전트 루프 없이 omp 세션으로 직행. `/omp` 만 보내면 사용법 안내.
PC 의 autorcode TUI에도 같은 `/omp <작업>` 이 있다(agent 루프 없이 omp 직행,
세션 키는 `shared` — TUI 안의 omp_harness 도구 위임과 같은 맥락을 공유).

### 세션 연속성
- 세션은 폰(chat id)별로 분리 저장: `~/.autorcode/omp-sessions/<chat>`
- 같은 폰의 다음 요청은 하네스가 이전 작업 맥락을 기억함
- 가족 다른 폰 세션과는 섞이지 않음

### 실행 환경
- 작업 디렉터리: 봇 워크스페이스 `~/autorcode-bot` (사진·음성 저장 위치와 같음)
- 사진/음성도 `/omp` 포함 일반 요청처럼 처리(파일 경로는 본문에 포함됨)

## 2. PC → 폰 (알림 발송)

omp는 MCP 서버 `autorcode`로 붙어 있음 (설정: `~/.omp/agent/mcp.json`,
서버 코드: `~/autorcode/harness/tgmcp.py`). 도구 3개:

| 도구 | 기능 |
|---|---|
| `mcp__autorcode_send_message` | 폰으로 메시지 전송. `chat_id` 생략 시 주인 폰. 허용 목록 밖 chat은 거부 |
| `mcp__autorcode_server_status` | 서버 상태 요약 조회(디스크/메모리/GPU/ollama/오류로그) — 전송 안 함 |
| `mcp__autorcode_send_report` | 서버 상태 요약을 폰으로 전송 |

- 새 omp 세션은 자동 로드. 이미 열려 있는 세션은 `/mcp reload` 한 번.
- 봇이 위임해서 돌고 있는 headless 세션도 이 도구들을 쓰므로,
  긴 작업 중 진행상황을 폰으로 푸시할 수 있음.
- 텔레그램 문자 한도 4096자 — 본 서버는 3900자로 잘라서 보냄.

## 3. 설정 (환경변수)

| 변수 | 기본값 | 설명 |
|---|---|---|
| `AUTORCODE_OMP_BIN` | `~/.local/bin/omp` | omp 바이너리 경로 |
| `AUTORCODE_OMP_SESSION_DIR` | `~/.autorcode/omp-sessions` | 폰별 하네스 세션 루트 |
| `AUTORCODE_OMP_TIMEOUT` | `900` (초) | 하네스 작업당 타임아웃 |
| `AGENTUPBOT_TOKEN` | — | 봇 토큰 (`~/.autorcode/bot.env`) |
| `AGENTUPBOT_CHAT` | — | 허용 채팅 목록, 첫 번째가 주인 |

시스템드 사용자 서비스에서 돌림: `~/.config/systemd/user/autorcode-bot.service`
→ 변경 후 `systemctl --user restart autorcode-bot`

## 4. 보안

- 전송 대상은 `AGENTUPBOT_CHAT` 허용 목록 4개 chat로 고정. 목록 밖 `chat_id`는 서버가 거부(fail-closed).
- 토큰은 git/설정 코드에 없고 bot.env( systemd EnvironmentFile )에서만 읽음.
- 역방향 브리지는 `sendMessage`만 사용 → 봇 폴러(getUpdates)와 409 충돌 없음.
- omp는 기본 approvalMode=yolo로 headless 실행 — 봇과 동일한 신뢰 경계(서버 사용자 `younger` 권한).
- 토큰/허용 목록을 하나도 못 읽으면 모든 전송 도구가 오류로 닫힘.

## 5. 트러블슈팅

| 증상 | 처리 |
|---|---|
| "이미 작업 중입니다" | 봇은 동시에 1개 작업만. 최대 15분(워치독) 후 자동 해제 |
| `[omp 바이너리 없음]` | `AUTORCODE_OMP_BIN` 확인 (기본 `~/.local/bin/omp`) |
| `[omp 타임아웃]` | 작업이 길면 `AUTORCODE_OMP_TIMEOUT` 상향 후 서비스 재시작 |
| 봇이 무응답 | `systemctl --user status autorcode-bot`, 로그: `tail -50 ~/agent-bot.log` |
| 폴링 409 Conflict | 같은 토큰을 다른 프로세스가 폴링 중 — 중복 띄운 것 내리기 |
| omp에서 mcp 도구 안 보임 | 세션에서 `/mcp reload` 또는 새 세션. `/mcp list` 로 확인 |
| `[거부] 허용되지 않은 chat` | 해당 chat을 `~/.autorcode/bot.env`의 `AGENTUPBOT_CHAT`에 추가 후 봇 재시작 |

## 6. 테스트

```
cd ~/autorcode && python3 -m unittest tests.test_tgmcp tests.test_bot 2>&1 | tail -3
```
기대: `OK` (전송 가드·프로토콜·봇 분배 테스트, 실제 텔레그램 트래픽 없음)
