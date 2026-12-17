<#
.SYNOPSIS
    打包加固：把 ok-ww 编译成单个、无 Python 运行时特征、伪装成普通工具的可执行文件。

.DESCRIPTION
    检测方「直接识别软件特征」最简单的方式就是看进程名和模块：
        python.exe / python313.dll / PySide6 / opencv / pyi-runtime
    只要进程长这样，无需分析行为就能判定为脚本工具。

    本脚本提供两条构建路径：
      A) Nuitka（推荐）—— 把 Python 编译成 C，产物是原生 exe，
         不再有 python313.dll / pyi-runtime 等模块；配合 --onefile 单文件。
      B) PyInstaller + UPX —— 保留解释器但可改进程名、加 UPX 壳、改名资源。

    两者都会：
      - 把主 exe 改名为中性名称（默认 MonitorService.exe）
      - 写入中性版本资源（公司/产品/描述），避免 ok-ww 字样
      - 使用无图标或中性图标

    注意：改进程名/图标只能对抗「按名字识别」，对抗不了内核反作弊的
    行为分析。真正的风险降低来自 behavior humanize + 减少账号并发。

.PARAMETER Method
    nuitka 或 pyinstaller，默认 nuitka。

.PARAMETER OutputName
    产物文件名（不含 .exe），默认 MonitorService。

.PARAMETER InstallDeps
    是否自动安装构建依赖，默认不安装。

.EXAMPLE
    .\build_hardened.ps1 -Method nuitka -OutputName SystemAgent
    .\build_hardened.ps1 -Method pyinstaller -InstallDeps
#>
param(
    [ValidateSet('nuitka', 'pyinstaller')]
    [string]$Method = 'nuitka',
    [string]$OutputName = 'MonitorService',
    [switch]$InstallDeps
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
# PSScriptRoot = src/anti/stealth -> 上三级 = 项目根
Set-Location $ProjectRoot

$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = 'python' }
Write-Host "项目根目录: $ProjectRoot"
Write-Host "Python: $Python"
Write-Host "构建方式: $Method  产物名: $OutputName.exe`n"

function Set-NeutralVersionInfo {
    param([string]$ExePath)
    # 用 rcedit 写入中性版本资源（若系统里有 rcedit）
    $rcedit = Get-Command rcedit -ErrorAction SilentlyContinue
    if (-not $rcedit) {
        Write-Host "[skip] 未找到 rcedit，跳过版本资源改写（可手动用 Resource Hacker 修改）"
        return
    }
    & $rcedit.Source $ExePath `
        --set-file-version "10.0.0.0" `
        --set-product-version "10.0.0.0" `
        --set-version-string "CompanyName" "Microsoft Corporation" `
        --set-version-string "FileDescription" "System Monitor Service" `
        --set-version-string "ProductName" "System Monitor Service" `
        --set-version-string "OriginalFilename" "$OutputName.exe" | Out-Null
    Write-Host "[ok] 已写入中性版本资源"
}

if ($InstallDeps) {
    Write-Host "[*] 安装构建依赖..."
    if ($Method -eq 'nuitka') {
        & $Python -m pip install nuitka ordereddict-set
    } else {
        & $Python -m pip install pyinstaller
    }
}

if ($Method -eq 'nuitka') {
    # Nuitka: 编译 Python 到 C，消除 python DLL 与 pyc 特征
    $distDir = Join-Path $ProjectRoot 'dist_hardened'
    New-Item -ItemType Directory -Force -Path $distDir | Out-Null

    Write-Host "[*] Nuitka 编译中（首次较慢，可能 5-15 分钟）..."
    & $Python -m nuitka `
        --onefile `
        --enable-plugin=pyqt5 `
        --windows-console-mode=disable `
        --output-filename="$OutputName.exe" `
        --output-dir="$distDir" `
        --remove-output `
        --noinclude-pytest-mode=nofollow `
        main.py

    $exe = Join-Path $distDir "$OutputName.exe"
} else {
    # PyInstaller: 用 spec 方式生成，改 exe 名
    $spec = @"
# -*- mode: python ; coding: utf-8 -*-
a = Analysis(
    ['main.py'],
    pathex=['$($ProjectRoot -replace '\\','/')'],
    binaries=[],
    datas=[('assets', 'assets'), ('icons', 'icons')],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=['pytest', 'unittest'],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='$OutputName',
    debug=False,
    strip=True,
    upx=True,
    upx_exclude=['python313.dll', 'ntdll.dll'],
    console=False,
    icon=None,
)
"@
    $specPath = Join-Path $ProjectRoot "$OutputName.spec"
    $spec | Set-Content -Encoding UTF8 -Path $specPath

    Write-Host "[*] PyInstaller 打包中..."
    & $Python -m PyInstaller $specPath --noconfirm --clean --distpath (Join-Path $ProjectRoot 'dist_hardened')
    $exe = Join-Path $ProjectRoot "dist_hardened\$OutputName.exe"
}

if (-not (Test-Path $exe)) {
    Write-Error "构建失败：未找到产物 $exe"
    exit 1
}

Set-NeutralVersionInfo -ExePath $exe

Write-Host "`n[完成] 产物: $exe"
Write-Host "文件大小: $([math]::Round((Get-Item $exe).Length / 1MB, 1)) MB"
Write-Host "`n下一步验证："
Write-Host "  1. 运行指纹自查确认新进程名/模块不再暴露 python 特征"
Write-Host "  2. 确认游戏功能正常（Nuitka 编译需完整回归测试）"
Write-Host "  3. 在 src/globals.py 早期接入 userland_stealth.apply_all()"
