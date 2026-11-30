param(
    [string]$Python = "",
    # 留空则自动从 CHANGELOG.md 顶部取最新版本号（第一行 `## vX.Y.Z — ...`）。
    # 曾写死 "0.84.1"，结果 0.85~0.87 每轮打包都产出同名 zip 互相覆盖，
    # 交付物名字与实际版本不符——留空自动取，避免再犯。
    [string]$Version = ""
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

# 版本号：未显式指定时从 CHANGELOG.md 顶部取，保证 zip 名字与发布版本一致。
if ([string]::IsNullOrWhiteSpace($Version)) {
    $changelog = Join-Path $root "CHANGELOG.md"
    if (Test-Path -LiteralPath $changelog) {
        $head = Get-Content -LiteralPath $changelog -TotalCount 20 -Encoding UTF8
        foreach ($line in $head) {
            if ($line -match '^##\s+v(\d+\.\d+\.\d+)') {
                $Version = $Matches[1]
                break
            }
        }
    }
    if ([string]::IsNullOrWhiteSpace($Version)) {
        throw "未能从 CHANGELOG.md 解析版本号，请用 -Version 参数显式指定。"
    }
}
Write-Host "打包版本: $Version"

# v0.78.0：SenseVoice 本地 ASR 模型（约 229MB）按约定不入 git，打包前按需下载。
# 脚本幂等（已存在且大小匹配则跳过）+ 大小校验，网络失败即中止——绝不打出
# 一个「打开话筒才发现没模型」的包。
$asrFetch = Join-Path $root "tools\download_asr_model.py"
& $Python $asrFetch
if ($LASTEXITCODE -ne 0) {
    throw "本地 ASR 模型下载/校验失败（退出码 $LASTEXITCODE），打包中止"
}

# 打包前把旧输出目录改名挪开：既保留旧包便于回滚，也避免 PyInstaller
# 在 COLLECT 阶段批量删除大目录时被系统的删除保护拦截。
$dist = Join-Path $root "dist\AI-Desktop-Pet"
# v0.44.0：记下旧包里的配置。用户在运行中改的设置（供应商/模型、形象、尺寸、
# 热键……）只存在旧包目录里；归档后它跟着旧目录走，后面由 inherit_config.py 继承。
$archived = ""
$previousConfig = ""
if (Test-Path -LiteralPath $dist) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $archived = Join-Path $root ("dist\AI-Desktop-Pet.old-" + $stamp)
    Rename-Item -LiteralPath $dist -NewName (Split-Path -Leaf $archived)
    Write-Host "旧输出已归档为: $archived"
    $previousConfig = Join-Path $archived "config.json"
    if (-not (Test-Path -LiteralPath $previousConfig)) {
        $previousConfig = ""
    }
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

# v0.44.0：新包配置继承上一版包内 config.json，不再用源码 config.json 覆盖。
# 源码 config 只是出厂模板，不等于用户设置——历史上三次打包用它冲掉了用户
# 在运行中改的设置。只有首次打包（没有旧包）才退回模板。
# 两个来源都保留明文密钥护栏：API Key 不写在 config.json（api_key 恒为空，
# Key 走 DPAPI 加密的 key.dat）。绝不允许 EXE 首次启动从默认模板重建配置——
# 那样会把形象重置成默认。
$config = Join-Path $dist "config.json"
$srcConfig = Join-Path $root "config.json"
if (Test-Path -LiteralPath $config) {
    Remove-Item -LiteralPath $config
}
$inheritArgs = @("tools\inherit_config.py", "--out", $config, "--template", $srcConfig)
if (-not [string]::IsNullOrWhiteSpace($previousConfig)) {
    $inheritArgs += @("--previous", $previousConfig)
}
& $Python @inheritArgs
if ($LASTEXITCODE -ne 0) {
    throw "写入包内 config.json 失败（退出码 $LASTEXITCODE）；配置含明文密钥或已损坏，拒绝打包"
}
if (-not (Test-Path -LiteralPath (Join-Path $dist "AI-Desktop-Pet.exe"))) {
    throw "Build output is missing AI-Desktop-Pet.exe"
}

# v0.35.1：快捷方式自愈。历史踩坑——桌面「小伴桌宠.lnk」曾指向带时间戳的
# 旧归档目录（old-20261124-014758），每次打包只归档旧目录、写同名新目录，
# 快捷方式却从不更新，用户一直在跑修复前的老 EXE（唤醒词报错、形象被重置、
# 新能力全没生效）。这里每次打包后把 .lnk 校正回固定新目录。失败只警告，
# 不阻断打包（快捷方式缺失时用户仍可从 dist 目录手动启动）。
$shortcutFix = Join-Path $root "tools\fix_shortcut.py"
if (Test-Path -LiteralPath $shortcutFix) {
    try {
        $fixOut = & $Python $shortcutFix 2>&1
        Write-Host ($fixOut | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "快捷方式校正失败，请手动检查桌面「小伴桌宠.lnk」"
        }
    } catch {
        Write-Warning "快捷方式校正异常：$($_.Exception.Message)"
    }
}

$zip = Join-Path $root "dist\AI-Desktop-Pet-$Version-win64.zip"
if (Test-Path -LiteralPath $zip) {
    Remove-Item -LiteralPath $zip
}
Compress-Archive -Path (Join-Path $dist "*") -DestinationPath $zip -CompressionLevel Optimal
Write-Output "Built: $dist"
Write-Output "Package: $zip"
