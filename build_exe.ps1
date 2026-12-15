# 一键打包《燕园课匣 (PKU-CourseBox)》Windows 绿色免安装版压缩包
$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$IconIco = Join-Path $Root "assets\app_icon.ico"
$IconJpg = Join-Path $Root "assets\燕园课匣_icon.jpg"
$ReleaseDir = Join-Path $Root "release"
$DistDir = Join-Path $ReleaseDir "build_out"
$ZipPath = Join-Path $ReleaseDir "燕园课匣_PKU-CourseBox_v1.0_Win64绿色版.zip"

if (-not (Test-Path $VenvPython)) {
    Write-Error "未找到虚拟环境 .venv"
}

Write-Host "[1/3] 使用 PyInstaller 构建 燕园课匣.exe (带定制图标)..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
if (Test-Path $DistDir) { Remove-Item $DistDir -Recurse -Force }

& $VenvPython -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name "燕园课匣" `
    --icon $IconIco `
    --distpath $DistDir `
    --add-data "web;web" `
    --collect-all "imageio_ffmpeg" `
    --collect-all "webview" `
    --hidden-import "uvicorn.logging" `
    --hidden-import "uvicorn.loops" `
    --hidden-import "uvicorn.loops.auto" `
    --hidden-import "uvicorn.protocols" `
    --hidden-import "uvicorn.protocols.http" `
    --hidden-import "uvicorn.protocols.http.auto" `
    --hidden-import "uvicorn.protocols.websockets" `
    --hidden-import "uvicorn.protocols.websockets.auto" `
    --hidden-import "uvicorn.lifespan" `
    --hidden-import "uvicorn.lifespan.on" `
    --hidden-import "websockets" `
    --hidden-import "websockets.legacy" `
    --hidden-import "websockets.legacy.server" `
    run_app.py

Write-Host "[2/3] 整理绿色免安装目录与使用说明..." -ForegroundColor Cyan
$AppFolder = Join-Path $DistDir "燕园课匣"
Copy-Item $IconJpg (Join-Path $AppFolder "燕园课匣_图标.jpg") -Force

$ReadmeTxt = @"
============================================================
         燕园课匣 (PKU-CourseBox) v1.0 绿色免安装版
============================================================

【使用步骤】
1. 请先将本压缩包完整解压到任意文件夹（例如 D:\Tools\燕园课匣\）；
2. 双击文件夹内的「燕园课匣.exe」即可直接启动（无需安装 Python 或 FFmpeg）；
3. 点击右上角「内置窗口登录 IAAA」，完成北京大学统一身份认证；
4. 点击「刷新课程」，按学期筛选课程，可整门增量同步，也可点击
   「挑选课件 / 视频 →」在课程内多选批量下载或单独下载；
5. 下载后的文件默认保存在：文档\PKU_Courses\<学期>\<课程名>\
   （可在左侧「偏好设置」中自定义路径、并发数及自动提取 MP3 开关）。

【合规与版权声明】
本工具仅用于同步本人已选修课程的个人离线学习备份，不保存明文密码、
不绕过任何权限控制或 DRM 加密。课程课件与视频版权归北京大学及授课
教师所有，请勿二次传播或商用。
"@
Set-Content -Path (Join-Path $AppFolder "使用说明.txt") -Value $ReadmeTxt -Encoding UTF8

Write-Host "[3/3] 封装绿色免安装版压缩包..." -ForegroundColor Cyan
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
Compress-Archive -Path $AppFolder -DestinationPath $ZipPath -CompressionLevel Optimal -Force

$zipSizeMB = [math]::Round(((Get-Item $ZipPath).Length / 1MB), 1)
Write-Host "全部完成！压缩包：$ZipPath (${zipSizeMB} MB)" -ForegroundColor Green
