<#
.SYNOPSIS
    运行全部测试后，使用 PyInstaller 将 STM32 VS Code Toolbox 打包为单文件 Windows 可执行程序 (.exe)。
.EXAMPLE
    .\build_exe.ps1
    .\build_exe.ps1 -Python .venv\Scripts\python.exe -InstallPyInstaller
    .\build_exe.ps1 -SkipTests
#>
param(
    [string]$Python = "",
    [switch]$InstallPyInstaller,
    [switch]$SkipTests,
    [string]$OutputName = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

# 1. 选择 Python：显式参数 > 项目 .venv > PATH 中的 python
if (-not $Python) {
    $venvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    $Python = if (Test-Path $venvPy) { $venvPy } else { "python" }
}
Write-Host "[1/4] 使用 Python：$Python" -ForegroundColor Cyan
& $Python --version
if ($LASTEXITCODE -ne 0) { Write-Host "无法运行 $Python" -ForegroundColor Red; exit 1 }

& $Python -c "import PySide6" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "该 Python 未安装 PySide6，请先执行：$Python -m pip install -r requirements.txt" -ForegroundColor Red
    exit 1
}

$Version = (& $Python -c "import core; print(core.__version__)").Trim()
if (-not $OutputName) { $OutputName = "STM32_VSCode_Toolbox_v$Version" }

# 2. 打包前先跑测试
if (-not $SkipTests) {
    Write-Host "[2/4] 运行自动化测试..." -ForegroundColor Cyan
    $env:QT_QPA_PLATFORM = "offscreen"
    & $Python -B -m unittest tests.test_core tests.test_ui tests.test_features
    if ($LASTEXITCODE -ne 0) { Write-Host "测试未通过，已停止打包。" -ForegroundColor Red; exit $LASTEXITCODE }
} else {
    Write-Host "[2/4] 已按参数跳过测试" -ForegroundColor Yellow
}

# 3. PyInstaller
& $Python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
if ($LASTEXITCODE -ne 0) {
    if ($InstallPyInstaller) {
        & $Python -m pip install pyinstaller
    } else {
        Write-Host "未检测到 PyInstaller。请执行：$Python -m pip install pyinstaller，或加 -InstallPyInstaller" -ForegroundColor Red
        exit 1
    }
}

$WorkDir = Join-Path $ProjectRoot "build"
Write-Host "[3/4] 打包单文件 exe（无控制台、不使用 UPX 以降低杀软误报）：$OutputName.exe ..." -ForegroundColor Cyan
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --noupx `
    --name "$OutputName" `
    --workpath "$WorkDir" `
    --specpath "$WorkDir" `
    main.py
if ($LASTEXITCODE -ne 0) { Write-Host "PyInstaller 打包失败（退出码 $LASTEXITCODE）。" -ForegroundColor Red; exit $LASTEXITCODE }

$OutputExe = Join-Path $ProjectRoot "dist\$OutputName.exe"
if (-not (Test-Path $OutputExe)) { Write-Host "未找到预期产物：$OutputExe" -ForegroundColor Red; exit 1 }
$SizeMB = [Math]::Round((Get-Item $OutputExe).Length / 1MB, 2)
$Hash = (Get-FileHash -Algorithm SHA256 $OutputExe).Hash.ToLower()
"$Hash  $OutputName.exe" | Set-Content -Encoding ascii (Join-Path $ProjectRoot "dist\$OutputName.exe.sha256")
Write-Host "[4/4] 打包成功：$OutputExe ($SizeMB MB)" -ForegroundColor Green
Write-Host "      SHA256：$Hash（已写入 .sha256 文件，发布时一并上传）" -ForegroundColor Green
Write-Host "      发布 Release 时只上传 .exe 与 .sha256，不要上传 dist\ 下的其它内容。" -ForegroundColor Yellow
