#!/usr/bin/env bash
# autorcode 설치 — "받아서 실행 한 번"으로 PATH에 등록한다.
#   bash install.sh            → ~/.local/bin/autorcode (+ autormini)
#   bash install.sh /usr/bin   → 시스템(권한 필요 시 sudo)
#
# 윈도우는 가능하면 PowerShell 에서 install.ps1 (원클릭). 이 스크립트는 Git Bash
# (MSYS) 사용자용: BIN 에 autorcode.cmd / autormini.cmd 셈을 만들어 PowerShell·CMD
# 에서 바로 쓰게 한다. GPU(라데온 포함) 감지 실측은 scripts/radeon_check.ps1.
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${1:-$HOME/.local/bin}"

IS_WIN=0
case "$(uname -s 2>/dev/null):${OS:-}" in
  MINGW*|MSYS*|CYGWIN*|*:Windows_NT) IS_WIN=1 ;;
esac

# 1) python 존재 + 버전(3.9+) 확인 — 윈도우 Git Bash 는 python3 가 아니라 python
PY=python3
command -v $PY >/dev/null 2>&1 || PY=python
if ! command -v $PY >/dev/null 2>&1; then
  echo "[오류] python 없음 — 설치 필요:"
  if [ "$IS_WIN" = 1 ]; then
    echo "  https://www.python.org/downloads/  (설치 시 'Add python.exe to PATH' 체크)"
  else
    echo "  Ubuntu/Debian: sudo apt-get install -y python3"
    echo "  RHEL/CentOS:   sudo dnf install -y python3"
  fi
  exit 1
fi
PYVER=$($PY -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
if ! $PY -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "[오류] python $PYVER 은 너무 낮음 — 3.9 이상 필요."
  if [ "$IS_WIN" = 1 ]; then
    echo "  https://www.python.org/downloads/ 에서 최신 설치"
  else
    echo "  예: sudo apt-get install -y python3.9  또는 pyenv/deadsnakes PPA 사용"
  fi
  exit 1
fi

# 2) 실행 파일 등록
mkdir -p "$BIN"
chmod +x "$SRC/harness/cli.py" "$SRC/agent.py"
if [ "$IS_WIN" = 1 ]; then
  # .cmd 셈 — bash 경로를 윈도 경로로 바꿔 넣는다 (PowerShell/CMD 공용)
  PYEXE=$(cygpath -w "$(command -v $PY)")
  CLIPY=$(cygpath -w "$SRC/harness/cli.py")
  printf '@echo off\r\n"%s" "%s" %%*\r\n' "$PYEXE" "$CLIPY"  > "$BIN/autorcode.cmd"
  printf '@echo off\r\n"%s" "%s" mini %%*\r\n' "$PYEXE" "$CLIPY" > "$BIN/autormini.cmd"
  ln -sf "$SRC/harness/cli.py" "$BIN/autorcode" 2>/dev/null || true  # Git Bash 용
  ln -sf "$SRC/harness/cli.py" "$BIN/autormini" 2>/dev/null || true
else
  ln -sf "$SRC/harness/cli.py" "$BIN/autorcode"
  ln -sf "$SRC/harness/cli.py" "$BIN/autormini"
fi

# 3) 설치 검증 (등록된 실행 파일로 실제 실행)
if [ "$IS_WIN" = 1 ]; then
  RUN_OK=0
  cmd //c "$(cygpath -w "$BIN/autorcode.cmd") help" >/dev/null 2>&1 && RUN_OK=1
  if [ "$RUN_OK" != 1 ]; then
    echo "[오류] 설치 후 실행 검증 실패 — 원인 확인:"
    echo "  cmd /c \"$(cygpath -w "$BIN/autorcode.cmd")\" help"
    exit 1
  fi
else
  if ! "$BIN/autorcode" help >/dev/null 2>&1 || ! "$BIN/autormini" --help >/dev/null 2>&1; then
    echo "[오류] 설치 후 실행 검증 실패 — 다음으로 원인 확인:"
    echo "  $BIN/autorcode help && $BIN/autormini --help"
    exit 1
  fi
fi
echo "설치 완료: $BIN/autorcode (+ autormini)  (소스: $SRC)"

if [ "$IS_WIN" = 1 ]; then
  case ":$PATH:" in
    *":$BIN:"*) echo "바로 사용 가능 →  autorcode help / autormini" ;;
    *) WINBIN=$(cygpath -w "$BIN")
       echo "PowerShell 에서 영구 PATH 등록(한 번):"
       echo "  [Environment]::SetEnvironmentVariable('Path', \$env:Path + ';$WINBIN', 'User')"
       echo "  (등록 후 터미널 재시작)" ;;
  esac
else
  case ":$PATH:" in
    *":$BIN:"*) echo "바로 사용 가능 →  autorcode help / autormini" ;;
    *) echo "PATH 등록 후 사용:"
       for rc in ~/.bashrc ~/.zshrc; do [ -f "$rc" ] && { grep -q "$BIN" "$rc" || echo "export PATH=\"\$PATH:$BIN\"" >> "$rc"; echo "  $rc 에 추가함 (재로그인 또는 source)"; }; done ;;
  esac
fi

# 4) ollama 연결 상태 점검 (CLI 설치 자체는 성공이므로 경고만)
if ! "$BIN/autorcode" list >/dev/null 2>&1; then
  echo ""
  echo "[참고] ollama 연결 실패 — CLI는 정상 설치됨. 모델 실행만 아래로 준비:"
  if [ "$IS_WIN" = 1 ]; then
    echo "  https://ollama.com/download/windows 에서 설치 (라데온도 지원 — ROCm 내장)"
    echo "  설치 후 PowerShell:  ollama serve   (또는 ollama app 실행)"
  else
    echo "  curl -fsSL https://ollama.com/install.sh | sh   # ollama 설치"
    echo "  systemctl --user start ollama 2>/dev/null || sudo systemctl start ollama"
  fi
fi

# 5) GPU 감지 안내 — 라데온은 실측 스크립트로 확인
if [ "$IS_WIN" = 1 ]; then
  command -v nvidia-smi >/dev/null 2>&1 && echo "GPU: NVIDIA (nvidia-smi 감지됨)"
  command -v rocm-smi  >/dev/null 2>&1 && echo "GPU: AMD 라데온 (rocm-smi 감지됨)"
  if ! command -v nvidia-smi >/dev/null 2>&1 && ! command -v rocm-smi >/dev/null 2>&1; then
    echo "GPU: nvidia-smi/rocm-smi 모두 없음 — 폴백 감지(레지스트리)를 쓴다."
    echo "  라데온 실측:  PowerShell 에서  $SRC\\scripts\\radeon_check.ps1"
  fi
fi

# 6) (선택) TUI — Textual 이 없으면 안내만. 설치는 강제하지 않는다.
if $PY -c 'import textual' >/dev/null 2>&1; then
  echo "TUI 준비됨 →  autorcode tui   /   35B MoE 자동 분산 →  autormini"
else
  echo ""
  echo "[선택] 전체화면 TUI 를 쓰려면 Textual 설치:"
  echo "  pip install 'autorcode[tui]'   또는   pip install textual"
fi
