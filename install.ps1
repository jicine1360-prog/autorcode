# autormini / autorcode 원클릭 설치 (윈도우) — Git Bash 불필요.
# PowerShell 에서:
#   Set-ExecutionPolicy -Scope Process Bypass -Force; .\install.ps1
# 하는 일: python 확인 → 셈(autorcode.cmd/autormini.cmd) 생성 → PATH 등록 →
#          Textual(TUI) → ollama·GPU 확인 → 하드웨어 감지 실측까지 보여준다.
param([string]$BinDir)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$ok = $true

Write-Host "== autormini 설치 ==" -ForegroundColor Cyan

# 1) python — py 런처 우선, 없으면 python
$pyCmd = $null
foreach ($cand in @(@("py", "-3"), @("python", ""))) {
    $exe = Get-Command $cand[0] -ErrorAction SilentlyContinue
    if ($exe) { $pyCmd = $cand; break }
}
if (-not $pyCmd) {
    Write-Host "[오류] python 없음 — https://www.python.org/downloads/ 에서 설치" -ForegroundColor Red
    Write-Host "  (설치 시 'Add python.exe to PATH' 체크 필수) 후 다시 실행"
    exit 1
}
$pyExe = if ($pyCmd[1]) { "$($pyCmd[0]) $($pyCmd[1])" } else { $pyCmd[0] }
$ver = & $pyCmd[0] $pyCmd[1] -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
Write-Host "python $ver ($($pyCmd[0]))"
$minorOk = & $pyCmd[0] $pyCmd[1] -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"
if ($minorOk -ne 0) { Write-Host "[오류] python $ver 은 너무 낮음 — 3.9 이상 필요" -ForegroundColor Red; exit 1 }

# 2) 셈(.cmd) 생성 — pip 없이 소스 바로 실행 (harness/cli.py 가 자기 경로 처리)
if (-not $BinDir) { $BinDir = Join-Path $env:USERPROFILE "bin" }
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
$cliPy = Join-Path $root "harness\cli.py"
if (-not (Test-Path $cliPy)) { Write-Host "[오류] harness\cli.py 를 못 찾음 — 저장소 루트에서 실행할 것" -ForegroundColor Red; exit 1 }
@"
@echo off
"$($pyCmd[0])" $($pyCmd[1]) "$cliPy" %*
"@ | Out-File -Encoding default (Join-Path $BinDir "autorcode.cmd")
@"
@echo off
"$($pyCmd[0])" $($pyCmd[1]) "$cliPy" mini %*
"@ | Out-File -Encoding default (Join-Path $BinDir "autormini.cmd")
Write-Host "셈 생성: $BinDir\autorcode.cmd, autormini.cmd"

# 3) 사용자 PATH 등록 (이미 있으면 건너뜀)
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath -notlike "*$BinDir*") {
    [Environment]::SetEnvironmentVariable("Path", "$userPath;$BinDir", "User")
    $env:Path += ";$BinDir"
    Write-Host "PATH 등록: $BinDir (사용자 영구 — 새 터미널부터 적용)"
}

# 4) 설치 검증
& $pyCmd[0] $pyCmd[1] (Join-Path $root "harness\cli.py") help *> $null
if ($LASTEXITCODE -eq 0) { Write-Host "실행 검증 OK →  autorcode help / autormini" -ForegroundColor Green }
else { Write-Host "[경고] 실행 검증 실패 — 'python harness\cli.py help' 로 원인 확인" -ForegroundColor Yellow; $ok = $false }

# 5) (선택) TUI — Textual
& $pyCmd[0] $pyCmd[1] -c "import textual" *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[선택] 전체화면 TUI 용 Textual 설치 중... (실패해도 CLI 는 동작)"
    & $pyCmd[0] $pyCmd[1] -m pip install --user textual
}

# 6) ollama 확인 — 없으면 안내만
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    Write-Host "ollama 있음"
} else {
    Write-Host "[참고] ollama 없음 — https://ollama.com/download/windows 에서 설치" -ForegroundColor Yellow
    Write-Host "  (라데온도 ROCm 내장이라 그대로 가속됨)"
}

# 7) GPU 확인 + 하드웨어 실측 — "내 PC 에 뭐가 들어가는지" 바로 보여주기
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { Write-Host "GPU: NVIDIA 감지" }
elseif (Get-Command rocm-smi -ErrorAction SilentlyContinue) { Write-Host "GPU: AMD 라데온 감지" }
else {
    Write-Host "GPU: nvidia-smi/rocm-smi 없음 — 폴백 감지로 시도" -ForegroundColor Yellow
    Write-Host "  라데온 상세 실측:  $root\scripts\radeon_check.ps1"
}
Write-Host "`n== 하드웨어 감지 실측 — 네 PC 에 어떤 모델이 돌까? ==" -ForegroundColor Cyan
& $pyCmd[0] $pyCmd[1] -m harness.autoplan
if (-not $ok) { exit 1 }
