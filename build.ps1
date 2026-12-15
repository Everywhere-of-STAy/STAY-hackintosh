# ============================================================================
#  STAY-hackintosh 构建脚本
#
#  用法（在项目根目录下打开 PowerShell）：
#      powershell -ExecutionPolicy Bypass -File .\build.ps1
#
#  产物：
#      dist\STAY-hackintosh.exe                  单文件（内置 .NET 8 + WinAppSDK，97.5 MB）
#      dist\STAY-hackintosh-<版本>.zip           单文件压缩包（约 97 MB）★唯一正式产物
#
#  为什么是单文件 + 内置 .NET：
#      · 分发只有一个 exe，拷到任何 Windows 10 1809+ x64 机器都能双击运行
#      · .NET 8 运行时、Windows App SDK 运行时、Python 3.11.9、整个 OpCore 引擎全部内嵌
#      · 目标机器不需要预装任何东西，也不需要「首次运行.bat」
#
#  代价：
#      · 首次启动要把 ~244 MB 解包到 %TEMP%\.net\STAY-hackintosh\（实测 20~45 秒）
#      · 之后复用解包目录，窗口可见约 0.6 秒
#      · 换一个 build（exe 哈希变了）会重新解包一次
#
#  体积控制（100 MB 上限）：
#      · EnableCompressionInSingleFile=true   → 198 MB 压到 97.5 MB
#      · PublishReadyToRun=false              → 再省 17 MB（R2R 在解包面前收益可忽略）
#      · AI/ML/WebView2/Widgets 运行时资产排除（见 csproj）
#      · engine/、dist/ 不进发布输出（见 csproj）
#
#  环境要求：
#      - .NET 8 SDK（本机在 C:\Program Files\dotnet）
#      - Visual Studio 2022 Build Tools：提供 PRI 生成所需的 MSBuild 任务，
#        缺少它会在 MrtCore.PriGen.targets 报 MSB4062
# ============================================================================

$ErrorActionPreference = 'Stop'
$ProgressPreference    = 'SilentlyContinue'

$root   = $PSScriptRoot
$proj   = Join-Path $root 'STAY-hackintosh\STAY-hackintosh.csproj'
$dotnet = 'C:\Program Files\dotnet\dotnet.exe'
$dist   = Join-Path $root 'dist'
$exe    = Join-Path $dist 'STAY-hackintosh.exe'

# 版本号与 csproj 保持一致，避免改了 csproj 却还在打旧名字的包。
$projText = Get-Content $proj -Raw
$versionMatch = [regex]::Match($projText, '<Version>([^<]+)</Version>')
$version = if ($versionMatch.Success) { $versionMatch.Groups[1].Value } else { '1.0.0' }
$zip = Join-Path $dist "STAY-hackintosh-$version.zip"

if (-not (Test-Path $dotnet)) {
    $cmd = Get-Command dotnet -ErrorAction SilentlyContinue
    if (-not $cmd) { throw '找不到 dotnet，请安装 .NET 8 SDK。' }
    $dotnet = $cmd.Source
}

# python 不一定在 PATH 里（Windows 商店的 python 别名会直接报错），
# 先按几个常见位置找一遍，找不到就用 PATH 上的。
$python = $null
foreach ($cand in @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
        (Join-Path $env:USERPROFILE '.workbuddy\binaries\python\versions\3.13.12\python.exe'),
        'C:\Python313\python.exe', 'C:\Python312\python.exe', 'C:\Python311\python.exe')) {
    if ($cand -and (Test-Path $cand)) { $python = $cand; break }
}
if (-not $python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source }
}

function Remove-Tree([string]$path) {
    if (-not [System.IO.Directory]::Exists($path)) { return }
    $all = [System.IO.Directory]::GetFiles($path, '*', [System.IO.SearchOption]::AllDirectories)
    foreach ($f in $all) { [System.IO.File]::SetAttributes($f, [System.IO.FileAttributes]::Normal) }
    foreach ($f in $all) { [System.IO.File]::Delete($f) }
    $dirs = [System.IO.Directory]::GetDirectories($path, '*', [System.IO.SearchOption]::AllDirectories) |
            Sort-Object -Property Length -Descending
    foreach ($d in $dirs) { [System.IO.Directory]::Delete($d, $true) }
    [System.IO.Directory]::Delete($path, $true)
}

# 上次构建/冒烟启动的 exe 会占用自身，直接 Delete 会中断构建。
# 只结束路径就在本次发布目录里的旧实例，不碰用户从别处打开的副本。
$runningOld = @(Get-Process -Name 'STAY-hackintosh' -ErrorAction SilentlyContinue |
                Where-Object { $_.Path -and $_.Path.StartsWith($dist, [System.StringComparison]::OrdinalIgnoreCase) })
foreach ($old in $runningOld) {
    Write-Host "  关闭旧发布实例 PID $($old.Id)…" -ForegroundColor DarkYellow
    Stop-Process -Id $old.Id -Force -Confirm:$false
    try { $old.WaitForExit(5000) | Out-Null } catch { }
}
Start-Sleep -Milliseconds 700   # 等文件句柄真正释放

# 清掉 dist 里的旧形态产物（文件夹版 / 测试目录 / 旧 zip），避免混淆。
Remove-Tree (Join-Path $dist 'STAY-hackintosh')
Remove-Tree (Join-Path $dist 'portable')
Remove-Tree (Join-Path $dist 'perf-folder')
Remove-Tree (Join-Path $dist 'perf-test')
Remove-Tree (Join-Path $dist 'STAY-hackintosh-selfcontained')
if ([System.IO.File]::Exists($exe)) { [System.IO.File]::Delete($exe) }
Get-ChildItem $dist -File -Filter 'STAY-hackintosh-*.zip' -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -ne [System.IO.Path]::GetFileName($zip) } |
    ForEach-Object { [System.IO.File]::Delete($_.FullName) }
if ([System.IO.File]::Exists($zip)) { [System.IO.File]::Delete($zip) }

# ------------------------------------------------------------ 0. 清理编译中间产物
Write-Host '[0/4] 清理编译中间产物…' -ForegroundColor Cyan
Remove-Tree (Join-Path $root 'STAY-hackintosh\obj')
Remove-Tree (Join-Path $root 'STAY-hackintosh\bin')

# dotnet publish 会把单文件解包目录留在 %TEMP%\.net\<项目名>，每个约 244 MB。
# 多次构建后这里会堆积数 GB，导致后续 OpCore 下载/解压报 Errno 28。
$publishTemp = Join-Path $env:TEMP '.net\STAY-hackintosh'
if ([System.IO.Directory]::Exists($publishTemp)) {
    try { Remove-Tree $publishTemp }
    catch { Write-Host "  [跳过] 发布临时目录未完全清理：$($_.Exception.Message)" -ForegroundColor DarkYellow }
}

# ------------------------------------------------------- 1. 生成内嵌运行时资源
Write-Host '[1/4] 生成内嵌资源（引擎）…' -ForegroundColor Cyan
$pyRuntime = Join-Path $root '.build\runtime\Python\python.exe'
$resDir    = Join-Path $root 'STAY-hackintosh\Resources'
if (Test-Path $pyRuntime) {
    & $python (Join-Path $root 'tools\make_embedded.py')
    if ($LASTEXITCODE -ne 0) { throw "生成内嵌资源失败（退出码 $LASTEXITCODE）。" }
}
elseif ((Test-Path (Join-Path $resDir 'Engine.zip')) -and (Test-Path (Join-Path $resDir 'PythonRuntime.zip')) -and
        (Test-Path (Join-Path $resDir 'manifest.json'))) {
    # 没有本地离线运行时时也要把改过的引擎重新打进去，否则界面上的新功能
    # 用的还是旧引擎（--skip-verify / --disk-file / PHASE 行）。
    & $python (Join-Path $root 'tools\make_embedded.py') --engine-only
    if ($LASTEXITCODE -ne 0) { throw "重打引擎包失败（退出码 $LASTEXITCODE）。" }
    Write-Host '      [提示] 没有 .build\runtime\Python，仅重打了引擎（运行时沿用现有 Resources）' -ForegroundColor Yellow
}
else {
    throw '缺少离线运行时 .build\runtime\Python，且 Resources 里没有现成的 zip，请先准备运行时。'
}

# ------------------------------------------------------------ 2. 发布单文件
Write-Host '[2/4] 发布单文件版（内置 .NET 8 + WinAppSDK，约 97 MB）…' -ForegroundColor Cyan
& $dotnet publish $proj -c Release -r win-x64 -p:Platform=x64 `
    -p:PublishSingleFile=true `
    -p:SelfContained=true -p:WindowsAppSDKSelfContained=true `
    -p:EnableCompressionInSingleFile=true -p:PublishReadyToRun=false `
    -p:DebugType=none -o $dist
if ($LASTEXITCODE -ne 0) { throw "发布单文件版失败（退出码 $LASTEXITCODE）。" }

# ------------------------------------------------------------ 3. 校验
Write-Host '[3/4] 校验产物…' -ForegroundColor Cyan
if (-not [System.IO.File]::Exists($exe)) { throw '缺少 STAY-hackintosh.exe。' }
$exeMb = [math]::Round((Get-Item $exe).Length / 1MB, 1)
if ($exeMb -gt 100) { throw "单文件 $exeMb MB，超过 100 MB 上限。" }
$files = @(Get-ChildItem $dist -File)
Write-Host ("      单文件：{0} MB，dist 目录共 {1} 个文件" -f $exeMb, $files.Count)

# ------------------------------------------------------------ 4. 打包
Write-Host '[4/4] 打包 zip…' -ForegroundColor Cyan
# Compress-Archive 对刚写出的大 exe 很敏感：Defender 实时扫描期间会报
# 「文件正由另一进程使用」。用 Python 的 zipfile 打包，重试一次更稳。
$zipPy = @'
import os, sys, zipfile
exe, out = sys.argv[1], sys.argv[2]
if os.path.exists(out):
    os.remove(out)
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    z.write(exe, os.path.basename(exe))
'@
$zipDone = $false
for ($attempt = 1; $attempt -le 3 -and -not $zipDone; $attempt++) {
    $pyCode = $zipPy -replace "`r?`n", "`n"
    & $python -c $pyCode $exe $zip
    if ($LASTEXITCODE -eq 0 -and (Test-Path $zip)) { $zipDone = $true }
    else { Start-Sleep -Seconds 3 }
}
if (-not $zipDone) { throw "打包 zip 失败（已重试 3 次）：$zip" }
$zipMb = [math]::Round((Get-Item $zip).Length / 1MB, 1)

Write-Host ''
Write-Host '构建完成' -ForegroundColor Green
Write-Host ("  单文件 : {0}  ({1} MB)" -f $exe, $exeMb)
Write-Host ("  压缩包 : {0}  ({1} MB)" -f $zip, $zipMb)
Write-Host '  说明：首次启动需解包约 244 MB 到 %TEMP%（20~45 秒），之后约 0.6 秒。' -ForegroundColor DarkGray
