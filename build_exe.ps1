<#
.SYNOPSIS
    使用 PyInstaller 将 STM32 VS Code Toolbox 打包为单文件 Windows 可执行程序 (.exe)。
.EXAMPLE
    .\build_exe.ps1
    .\build_exe.ps1 -InstallPyInstaller
#>
param(
    [switch]$InstallPyInstaller,
    [string]$OutputName = "STM32_VSCode_Toolbox"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

Write-Host "[1/3] 检查 Python 与 PyInstaller..." -ForegroundColor Cyan
python --version

python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
$hasPyInstaller = ($LASTEXITCODE -eq 0)

if (-not $hasPyInstaller) {
    if ($InstallPyInstaller) {
        Write-Host "未检测到 PyInstaller，正在安装..." -ForegroundColor Yellow
        python -m pip install pyinstaller
    } else {
        Write-Host "未检测到 PyInstaller。请先执行：python -m pip install pyinstaller" -ForegroundColor Red
        Write-Host "或直接运行：.\build_exe.ps1 -InstallPyInstaller" -ForegroundColor Yellow
        exit 1
    }
}

Write-Host "[2/3] 开始打包单文件 exe（无控制台黑框）：$OutputName.exe ..." -ForegroundColor Cyan
python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "$OutputName" `
    --hidden-import "PySide6.QtCore" `
    --hidden-import "PySide6.QtGui" `
    --hidden-import "PySide6.QtWidgets" `
    main.py

if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller 打包失败（退出码 $LASTEXITCODE）。" -ForegroundColor Red
    exit $LASTEXITCODE
}

$OutputExe = Join-Path $ProjectRoot "dist\$OutputName.exe"
if (Test-Path $OutputExe) {
    $SizeMB = [Math]::Round((Get-Item $OutputExe).Length / 1MB, 2)
    Write-Host "[3/3] 打包成功：$OutputExe ($SizeMB MB)" -ForegroundColor Green
} else {
    Write-Host "未找到预期产物：$OutputExe" -ForegroundColor Red
    exit 1
}
