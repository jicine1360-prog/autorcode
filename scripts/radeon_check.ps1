# 라데온(AMD GPU) 감지 실측 — harness/autoplan.py 이 실제로 쓰는 감지 경로를
# 낱개로 보여준다. PowerShell 에서:  .\scripts\radeon_check.ps1
# 각 단계가 실패해도 계속 진행 — 어디서 감지가 끊기는지 보는 게 목적이다.
$ErrorActionPreference = "Continue"
$PSDefaultParameterValues['Out-File:Encoding'] = 'utf8'

Write-Host "== 1) rocm-smi (ROCm 런타임 — ollama 가속도 이걸로 판단) ==" -ForegroundColor Cyan
$rocm = Get-Command rocm-smi -ErrorAction SilentlyContinue
if ($rocm) {
    rocm-smi --showmeminfo vram --json 2>&1
    rocm-smi --showproductname 2>&1
} else {
    Write-Host "rocm-smi 없음 — AMD Software(Adrenalin) 설치 또는 ROCm 런타임 포함 버전 필요." -ForegroundColor Yellow
    Write-Host "  없어도 폴백 감지(아래 3번)로 VRAM 을 읽고, ollama 는 자체 감지로 GPU 를 쓴다."
}

Write-Host "`n== 2) Win32_VideoController (어댑터 이름 / AdapterRAM) ==" -ForegroundColor Cyan
Write-Host "주의: AdapterRAM 은 32비트 필드 — 4GB 넘는 카드는 음수/왜곡. 정확값은 3번."
Get-CimInstance Win32_VideoController | Select-Object Name,
    @{n = 'AdapterRAM_GiB'; e = { [math]::Round($_.AdapterRAM / 1GB, 1) }} |
    Format-Table -AutoSize

Write-Host "== 3) 레지스트리 qwMemorySize (4GB 초과 카드의 정확한 VRAM — autoplan 폴백 1순위) ==" -ForegroundColor Cyan
$cls = "HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
$found = 0
Get-ChildItem $cls -ErrorAction SilentlyContinue |
    Where-Object { $_.PSChildName -like '0*' } | ForEach-Object {
        $p = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
        if ($p.DriverDesc) {
            $mib = 0
            if ($p.qwMemorySize) { $mib = [math]::Round($p.qwMemorySize / 1MB) }
            "{0,-6} {1,-44} qwMemorySize={2,6:N0} MiB" -f $_.PSChildName, $p.DriverDesc, $mib
            $script:found = 1
        }
    }
if (-not $found) { Write-Host "레지스트리 키를 읽지 못함 — 2번 폴백(Win32_VideoController)으로 진행됨" -ForegroundColor Yellow }

Write-Host "`n== 4) NVMe (페이지인 감당 여부) ==" -ForegroundColor Cyan
try {
    $nv = Get-PhysicalDisk -ErrorAction Stop | Where-Object BusType -eq 'NVMe'
    if ($nv) { $nv | Select-Object FriendlyName, BusType, @{n = 'GB'; e = { [math]::Round($_.Size / 1GB) } } | Format-Table -AutoSize }
    else { Write-Host "NVMe 없음 — 예산 초과분 페이지인 불가(작은 모델로 폴백)" -ForegroundColor Yellow }
} catch {
    Write-Host "Get-PhysicalDisk 실패: $_" -ForegroundColor Yellow
    Write-Host "  (Storage 모듈 없는 시스템 — autoplan 도 같은 결과를 보고 NVMe 없음으로 처리)"
}

Write-Host "== 5) autorcode 실제 감지 코드 경로 (최종 결과) ==" -ForegroundColor Cyan
python -m harness.autoplan
