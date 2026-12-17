param(
    [string]$Version = "1.0.0",
    [string]$PlatformToolsDir = "C:\Users\12860\Downloads\platform-tools-latest-windows\platform-tools"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    throw "未找到 .venv\Scripts\python.exe，请先创建虚拟环境并安装依赖。"
}

Write-Host "[1/5] 运行自动化测试..." -ForegroundColor Cyan
$env:QT_QPA_PLATFORM = "offscreen"
& $Py -m pytest tests\test_core.py -v
if ($LASTEXITCODE -ne 0) {
    throw "单元测试未通过，中止打包。"
}

Write-Host "[2/5] 清理旧的 build / dist / release 目录..." -ForegroundColor Cyan
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $Root "build"), (Join-Path $Root "dist"), (Join-Path $Root "release")
New-Item -ItemType Directory -Force -Path (Join-Path $Root "release") | Out-Null

Write-Host "[3/5] 使用 PyInstaller 打包 OmniTerm.exe..." -ForegroundColor Cyan
& $Py -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name "OmniTerm" `
    --hidden-import "serial.tools.list_ports" `
    --hidden-import "serial.tools.list_ports_windows" `
    --collect-submodules "serial" `
    --exclude-module "pytest" `
    --exclude-module "PySide6.QtWebEngineCore" `
    --exclude-module "PySide6.QtWebEngineWidgets" `
    --exclude-module "PySide6.QtWebEngineQuick" `
    --exclude-module "PySide6.QtPdf" `
    --exclude-module "PySide6.QtPdfWidgets" `
    --exclude-module "PySide6.QtQuick" `
    --exclude-module "PySide6.QtQml" `
    --exclude-module "PySide6.Qt3DCore" `
    --exclude-module "PySide6.Qt3DRender" `
    --exclude-module "PySide6.QtMultimedia" `
    --exclude-module "PySide6.QtCharts" `
    --exclude-module "PySide6.QtDataVisualization" `
    (Join-Path $Root "main.py")

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败。"
}

$DistAppDir = Join-Path $Root "dist\OmniTerm"

Write-Host "[4/5] 集成 ADB (platform-tools) 与开源文档到发布目录..." -ForegroundColor Cyan
if (-not (Test-Path (Join-Path $PlatformToolsDir "adb.exe"))) {
    throw "未找到 adb.exe: $PlatformToolsDir"
}

$Sig = Get-AuthenticodeSignature (Join-Path $PlatformToolsDir "adb.exe")
if ($Sig.Status -ne "Valid") {
    throw "adb.exe 数字签名校验未通过 ($($Sig.Status))，已中止打包以确保发布包安全。"
}

$TargetPT = Join-Path $DistAppDir "platform-tools"
New-Item -ItemType Directory -Force -Path $TargetPT | Out-Null
foreach ($f in @("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "source.properties")) {
    $src = Join-Path $PlatformToolsDir $f
    if (Test-Path $src) {
        Copy-Item $src -Destination $TargetPT -Force
    }
}

Copy-Item (Join-Path $Root "README.md") -Destination $DistAppDir -Force
Copy-Item (Join-Path $Root "LICENSE") -Destination $DistAppDir -Force

Write-Host "[5/5] 生成可执行完整包与干净开源源码包..." -ForegroundColor Cyan
$FullZip = Join-Path $Root "release\OmniTerm-v$Version-win64-full.zip"
Compress-Archive -Path (Join-Path $DistAppDir "*") -DestinationPath $FullZip -CompressionLevel Optimal -Force

$StageSrc = Join-Path $Root "build\src_stage\OmniTerm-v$Version-source"
New-Item -ItemType Directory -Force -Path $StageSrc | Out-Null

# Copy clean source files only (no .venv, logs, settings.json, __pycache__, ._cache*)
$IncludeRootFiles = @("main.py", "run.bat", "requirements.txt", "build_release.ps1", "README.md", "LICENSE", ".gitignore")
foreach ($file in $IncludeRootFiles) {
    $src = Join-Path $Root $file
    if (Test-Path $src) {
        Copy-Item $src -Destination $StageSrc -Force
    }
}

foreach ($dirName in @("app", "tests")) {
    $srcDir = Join-Path $Root $dirName
    $dstDir = Join-Path $StageSrc $dirName
    Copy-Item $srcDir -Destination $dstDir -Recurse -Force
    Get-ChildItem $dstDir -Recurse -Force -Include "__pycache__", "*.pyc", ".pytest_cache" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

$SrcZip = Join-Path $Root "release\OmniTerm-v$Version-source.zip"
Compress-Archive -Path $StageSrc -DestinationPath $SrcZip -CompressionLevel Optimal -Force

Write-Host "打包完成:" -ForegroundColor Green
Get-Item $FullZip, $SrcZip | Select-Object FullName, Length
