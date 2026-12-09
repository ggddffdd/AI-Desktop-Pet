param(
    [string]$Python = "",
    # 留空则自动从 CHANGELOG.md 顶部取最新版本号（第一行 `## vX.Y.Z — ...`）。
    # 曾写死 "0.84.1"，结果 0.85~0.87 每轮打包都产出同名 zip 互相覆盖，
    # 交付物名字与实际版本不符——留空自动取，避免再犯。
    [string]$Version = "",
    # 默认走 PyInstaller 增量缓存；确需全量重建时显式传 -Clean。
    # 原脚本写死 --clean，每次都清缓存全量重来，Analysis 阶段多耗 2~3 分钟。
    [switch]$Clean,
    # 默认打包成功后只保留最近 1 份 .old-* 归档（旧的自动删）。
    # 需要保留全部旧包回滚时显式传 -KeepArchives。
    [switch]$KeepArchives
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

# 干净源码闸门：变异脚本若崩在还原之前（解释器路径错/超时/Ctrl+C），
# 改坏的源码会留在工作区；此时打包会把它打进发布包。在任何耗时步骤之前
# 先核验 app/ 与 main.py 无未提交的内容改动，脏就立刻中止。
$cleanGate = Join-Path $root "tools\check_clean_source.py"
& $Python $cleanGate
if ($LASTEXITCODE -ne 0) {
    throw "干净源码闸门未通过（退出码 $LASTEXITCODE），打包中止。请确认源码已提交干净；确需放行个别文件用 AI_DESKTOP_PET_ALLOW_DIRTY=app/xxx.py。"
}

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
$pyArgs = @("-m", "PyInstaller", "--noconfirm")
if ($Clean) { $pyArgs += "--clean" }
$pyArgs += "packaging\AI-Desktop-Pet.spec"
$proc = Start-Process -FilePath $Python `
    -ArgumentList $pyArgs `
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
# v0.97.1：Compress-Archive 单线程 Optimal 压 437MB/2535 文件约 2 分钟。
# 改为 7-Zip 多线程低压缩（-mx=1 -mmt=on），实测降到 40~60 秒。
# 7-Zip 装在非默认目录（本机 D:\7-Zip），必须走注册表探测而非硬编码路径。
$sevenZip = $null
foreach ($k in @('HKLM:\SOFTWARE\7-Zip', 'HKCU:\SOFTWARE\7-Zip')) {
    if (Test-Path $k) {
        $zProp = Get-ItemProperty -Path $k -ErrorAction SilentlyContinue
        $base = if (-not [string]::IsNullOrWhiteSpace($zProp.Path64)) { $zProp.Path64 } else { $zProp.Path }
        if (-not [string]::IsNullOrWhiteSpace($base)) {
            $cand = Join-Path $base '7z.exe'
            if (Test-Path -LiteralPath $cand) { $sevenZip = $cand; break }
        }
    }
}
if ($sevenZip) {
    Write-Host "使用 7-Zip: $sevenZip"
    $zipTimer = [Diagnostics.Stopwatch]::StartNew()
    & $sevenZip a -tzip "-mx=1" "-mmt=on" $zip (Join-Path $dist "*") | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "7z 压缩失败（退出码 $LASTEXITCODE）"
    }
    Write-Host ("7z 压缩完成，耗时 {0:N1}s" -f $zipTimer.Elapsed.TotalSeconds)
} else {
    Write-Warning "未找到 7-Zip（已查 HKLM/HKCU 的 Path64/Path），回退 Compress-Archive(Fastest)"
    Compress-Archive -Path (Join-Path $dist "*") -DestinationPath $zip -CompressionLevel Fastest
}
Write-Output "Built: $dist"
Write-Output "Package: $zip"

# 归档清理：只保留最近 1 份 .old-*，避免 dist 无限膨胀（每个约 837MB）。
# 注意 Rename-Item 是同卷元数据操作，不产生 832MB 数据写入，此段只控磁盘占用，
# 对构建速度无影响。必须在 config 继承之后执行——$previousConfig 指向刚归档那份。
#
# ⚠️ v1.0.6 起的加固（老写法的真实毛病）：
#
# ① 旧写法 `Remove-Item ... -ErrorAction SilentlyContinue` 会把失败吞成"看起来
#    成功"。实测：给目录里放一个被独占锁定的文件，`Remove-Item -Recurse -Force
#    -ErrorAction SilentlyContinue` 后目录**原封不动还在**，但既没有报错、
#    也不抛异常、`$?` 还可能是 True——上层完全无从得知删失败了。
#    真实后果：dist 里堆了 2 个旧归档（每个 837MB）没人知道，大哥只能手动清
#    （2026-12-03 实际发生过）。2535 个文件的目录被批量删除保护拦下时同理。
#    现在改为先探测可删性、逐目录删、失败要写明原因和手动清理命令。
#
# ② 清理失败**不能**阻断打包：走到这里 PyInstaller/配置继承/压缩/快捷方式
#    都已通过，产物已生成，清理只是磁盘占用兜底。
#
# ③ 不允许"静默失败"：删不掉必须说清是哪个目录、什么原因、怎么手动清。
#
# 📌 关于结尾 `exit 0`：它是防御性收尾，不是某个已验证 bug 的修复。2026-12-03
#    那次打包产物齐全却报退出码 1，当时怀疑是 `$?` 被 Remove-Item 污染所致；
#    事后用四种场景实测（SilentlyContinue 静默失败、锁定文件真失败、
#    $LASTEXITCODE 残留为 1、外层 `2>&1 | Tee-Object` 包装）**全部返回 0**，
#    该假设不成立，真实原因未复现。保留 `exit 0` 只为让任何残留污染都不影响
#    调用方判断；真正的失败在上面的 throw 处，不会走到这里。
if (-not $KeepArchives) {
    $archives = @(Get-ChildItem -LiteralPath (Join-Path $root "dist") -Directory `
        -Filter "AI-Desktop-Pet.old-*" -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending)
    $stale = @($archives | Select-Object -Skip 1)
    if ($stale.Count -eq 0) {
        Write-Host "归档清理：无需清理（dist 内 $($archives.Count) 份旧归档）"
    } else {
        # 先探测：能不能在这个目录里建/删文件。不能就一个都别硬删，
        # 直接给出原因和手动命令，别让 837MB 文件逐个报错刷屏。
        $distDir = Join-Path $root "dist"
        $probe = Join-Path $distDir ".cleanup_probe"
        $canWrite = $true
        try {
            New-Item -ItemType File -Path $probe -Force -ErrorAction Stop | Out-Null
        } catch {
            $canWrite = $false
            $probeError = $_.Exception.Message
        }
        if ($canWrite) {
            Remove-Item -LiteralPath $probe -Force -ErrorAction SilentlyContinue
        }

        if (-not $canWrite) {
            Write-Warning "归档清理跳过：dist 目录不可写（$probeError）。"
            Write-Warning "这通常是沙箱/安全软件的批量删除拦截，不是打包失败。"
            foreach ($dir in $stale) {
                Write-Warning ("  待手动清理: {0}" -f $dir.FullName)
            }
            Write-Warning ("手动清理命令: Remove-Item -LiteralPath '" +
                (Join-Path $distDir "AI-Desktop-Pet.old-*") + "' -Recurse -Force")
        } else {
            $failed = @()
            foreach ($dir in $stale) {
                Write-Host "清理旧归档: $($dir.Name)"
                # 不用 -ErrorAction SilentlyContinue：要拿到真实错误原因
                try {
                    Remove-Item -LiteralPath $dir.FullName -Recurse -Force -ErrorAction Stop
                } catch {
                    $failed += [pscustomobject]@{
                        Name = $dir.Name
                        Path = $dir.FullName
                        Why  = $_.Exception.Message
                    }
                }
            }
            if ($failed.Count -gt 0) {
                Write-Warning "有 $($failed.Count) 个旧归档没删掉（产物已正常生成，不影响使用）："
                foreach ($item in $failed) {
                    Write-Warning ("  {0}`n    原因: {1}" -f $item.Path, $item.Why)
                }
                Write-Warning ("手动清理: Remove-Item -LiteralPath '" +
                    $failed[0].Path + "' -Recurse -Force")
            } else {
                Write-Host "归档清理完成：删掉 $($stale.Count) 个旧归档，保留最近 1 份"
            }
        }
    }
} else {
    Write-Host "归档清理：已按 -KeepArchives 跳过（保留全部旧包）"
}

# 防御性收尾：把退出码钉死在 0。
# 走到这里说明 PyInstaller / 配置继承 / 压缩 / 快捷方式都已通过，产物已生成，
# 清理只是磁盘占用兜底，任何残留的 $? 或 $LASTEXITCODE 都不该影响调用方判断。
# 真正的失败在上面的 throw 处，不会走到这。（实测 `$?` 为 False、`$LASTEXITCODE`
# 残留为 1 都不会让 `powershell -File` 返回 1，所以这是保险丝而非修某个已验证 bug。）
exit 0

