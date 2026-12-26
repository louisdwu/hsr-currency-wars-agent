param(
    [switch]$DryRun,
    [int]$WaitSeconds = 5
)

$ErrorActionPreference = "Stop"
$LogPath = Join-Path $PSScriptRoot "close_starrail.log"
$ApiBase = "http://127.0.0.1:8770"
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# Bypass system/TUN proxy (e.g. Clash Verge) for loopback requests
[System.Net.WebRequest]::DefaultWebProxy = $null

function Write-Log {
    param([string]$Message)
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    $prefix = if ($DryRun) { "[DryRun] " } else { "" }
    $line = "[$ts] $prefix$Message"
    try {
        $dir = Split-Path -Parent $LogPath
        if ($dir -and -not (Test-Path $dir)) {
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
        }
        [System.IO.File]::AppendAllText($LogPath, $line + [Environment]::NewLine, $Utf8NoBom)
    } catch {
        # Ignore logging errors so shutdown flow can still continue
    }
    Write-Output $line
}

$exitCode = 0

try {
    Write-Log "开始执行定时关闭任务"

    # 1. Stop cwagent active run if running
    try {
        $status = Invoke-RestMethod -Method Get -Uri "$ApiBase/api/status" -TimeoutSec 5
        $run = $status.run
        if ($null -ne $run -and $run.running -eq $true) {
            Write-Log "检测到 cwagent 正在运行 (run_id=$($run.run_id), paused=$($run.paused), round=$($run.round))"
            if ($DryRun) {
                Write-Log ('跳过调用 POST ' + $ApiBase + '/api/play/stop ({"mode":"now"})')
            } else {
                $body = '{"mode":"now"}'
                $stopResp = Invoke-RestMethod -Method Post -Uri "$ApiBase/api/play/stop" -ContentType "application/json" -Body $body -TimeoutSec 5
                Write-Log "已调用 cwagent /api/play/stop (running=$($stopResp.running), stopping=$($stopResp.stopping))"

                $deadline = (Get-Date).AddSeconds($WaitSeconds)
                $stopped = ($stopResp.running -ne $true)
                while (-not $stopped -and (Get-Date) -lt $deadline) {
                    Start-Sleep -Seconds 1
                    try {
                        $check = Invoke-RestMethod -Method Get -Uri "$ApiBase/api/status" -TimeoutSec 3
                        if ($null -eq $check.run -or $check.run.running -ne $true) {
                            $stopped = $true
                        }
                    } catch {
                        Write-Log "等待 cwagent 停止时查询状态失败: $($_.Exception.Message)"
                        break
                    }
                }
                if ($stopped) {
                    Write-Log "cwagent 对局已停止"
                } else {
                    Write-Log "等待 ${WaitSeconds}s 后 cwagent 仍未完全退出，继续关闭游戏"
                }
            }
        } else {
            Write-Log "cwagent 当前无运行中的对局，跳过 stop 接口"
        }
    } catch {
        Write-Log "调用 cwagent 接口失败（继续关闭游戏）: $($_.Exception.Message)"
    }

    # 2. Close StarRail.exe
    $procs = @(Get-Process -Name "StarRail" -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) {
        Write-Log "StarRail.exe 未在运行"
    } else {
        $pids = ($procs | ForEach-Object { $_.Id }) -join ", "
        Write-Log "检测到 StarRail.exe 进程 PID: $pids"
        if ($DryRun) {
            Write-Log "跳过执行 taskkill /F /IM StarRail.exe"
        } else {
            $prevEap = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                $killOut = (& taskkill.exe /F /IM StarRail.exe 2>&1 | ForEach-Object { $_.ToString().Trim() }) -join " | "
                $killCode = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $prevEap
            }
            Write-Log "taskkill 执行完毕 (exit=$killCode): $killOut"
            Start-Sleep -Seconds 1
            $remain = @(Get-Process -Name "StarRail" -ErrorAction SilentlyContinue)
            if ($remain.Count -eq 0) {
                Write-Log "StarRail.exe 已成功关闭"
            } else {
                $remPids = ($remain | ForEach-Object { $_.Id }) -join ", "
                Write-Log "错误：StarRail.exe 仍在运行 (PID: $remPids)"
                $exitCode = 1
            }
        }
    }

    Write-Log "任务结束 (exit=$exitCode)"
} catch {
    Write-Log "未预期异常: $($_.Exception.Message)"
    $exitCode = 1
}

exit $exitCode
