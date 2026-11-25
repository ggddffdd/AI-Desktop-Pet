param(
    [string]$Python = "",
    [string]$Version = "0.13.0"
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

# 自动探测 Python：优先 PATH，其次常见安装位置。不再写死某台机器的用户名。
if ([string]::IsNullOrWhiteSpace($Python)) {
    $onPath = Get-Command python -ErrorAction SilentlyContinue
    if ($onPath) {
        & $onPath.Source -c "import PyInstaller, PySide6" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $Python = $onPath.Source
        }
    }
    if ([string]::IsNullOrWhiteSpace($Python)) {
        $localAppData = [Environment]::GetFolderPath("LocalApplicationData")
        $candidates = @(
            (Join-Path $localAppData "Programs\Python\Python312\python.exe"),
            (Join-Path $localAppData "Programs\Python\Python313\python.exe"),
            (Join-Path $localAppData "Programs\Python\Python311\python.exe")
        )
        foreach ($candidate in $candidates) {
            if (Test-Path -LiteralPath $candidate) {
                $Python = $candidate
                break
            }
        }
    }
}
if ([string]::IsNullOrWhiteSpace($Python) -or -not (Test-Path -LiteralPath $Python)) {
    throw "找不到带 PyInstaller/PySide6 的 Python。请用 -Python 参数显式指定路径。"
}
Write-Host "使用 Python: $Python"

# 打包前把旧输出目录改名挪开：既保留旧包便于回滚，也避免 PyInstaller
# 在 COLLECT 阶段批量删除大目录时被系统的删除保护拦截。
$dist = Join-Path $root "dist\AI-Desktop-Pet"
if (Test-Path -LiteralPath $dist) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $archived = Join-Path $root ("dist\AI-Desktop-Pet.old-" + $stamp)
    Rename-Item -LiteralPath $dist -NewName (Split-Path -Leaf $archived)
    Write-Host "旧输出已归档为: $archived"
}

$logDir = Join-Path $root "build"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stdoutLog = Join-Path $logDir "pyinstaller.stdout.log"
$stderrLog = Join-Path $logDir "pyinstaller.stderr.log"
# 环境变量里可能同时存在大小写不同的代理变量（https_proxy/HTTPS_PROXY），
# Start-Process 在 Windows 上会因字典键冲突抛异常。这里先在当前会话内合并去重，
# 只保留大写键，不影响系统全局环境。
$env:path = $env:path  # 确保存在
foreach ($pair in @(@("http_proxy", "HTTP_PROXY"), @("https_proxy", "HTTPS_PROXY"))) {
    $lower = $pair[0]; $upper = $pair[1]
    $lv = [Environment]::GetEnvironmentVariable($lower, "Process")
    $uv = [Environment]::GetEnvironmentVariable($upper, "Process")
    if ($null -ne $lv -or $null -ne $uv) {
        $merged = if ($uv) { $uv } else { $lv }
        [Environment]::SetEnvironmentVariable($lower, $null, "Process")
        [Environment]::SetEnvironmentVariable($upper, $merged, "Process")
    }
}
$proc = Start-Process -FilePath $Python `
    -ArgumentList @("-m", "PyInstaller", "--noconfirm", "--clean", "packaging\AI-Desktop-Pet.spec") `
    -WorkingDirectory $root -NoNewWindow -Wait -PassThru `
    -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog
Get-Content -LiteralPath $stdoutLog -Tail 5 -ErrorAction SilentlyContinue
Get-Content -LiteralPath $stderrLog -Tail 8 -ErrorAction SilentlyContinue
if ($proc.ExitCode -ne 0) {
    throw "PyInstaller failed with exit code $($proc.ExitCode); see $stderrLog"
}

# 用当前 config.json 作为打包初始配置，保留用户选定的形象/尺寸/热键/供应商等。
# 安全前提：API Key 不写在 config.json（api_key 恒为空，Key 走 DPAPI 加密的 key.dat），
# 且 config 内无邮箱/手机号等个人信息。绝不允许 EXE 首次启动从默认模板重建配置——
# 那样会把 shuaige 形象重置成默认 xuegao（雪糕）。
$config = Join-Path $dist "config.json"
$srcConfig = Join-Path $root "config.json"
if (Test-Path -LiteralPath $config) {
    Remove-Item -LiteralPath $config
}
if (Test-Path -LiteralPath $srcConfig) {
    $cfgText = Get-Content -LiteralPath $srcConfig -Raw
    if ($cfgText -match '"api_key"\s*:\s*"[^"]+"') {
        throw "config.json 含明文 api_key，拒绝打包（Key 应走 key.dat）"
    }
    Copy-Item -LiteralPath $srcConfig -Destination $config -Force
    Write-Host "已写入初始 config.json（保留形象/热键/供应商设置）"
} else {
    Write-Host "警告：源码无 config.json，EXE 首次启动将用默认形象 xuegao"
}
if (-not (Test-Path -LiteralPath (Join-Path $dist "AI-Desktop-Pet.exe"))) {
    throw "Build output is missing AI-Desktop-Pet.exe"
}

$zip = Join-Path $root "dist\AI-Desktop-Pet-$Version-win64.zip"
if (Test-Path -LiteralPath $zip) {
    Remove-Item -LiteralPath $zip
}
Compress-Archive -Path (Join-Path $dist "*") -DestinationPath $zip -CompressionLevel Optimal
Write-Output "Built: $dist"
Write-Output "Package: $zip"
