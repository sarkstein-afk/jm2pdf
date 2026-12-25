# 构建 Windows 单文件 exe（PyInstaller）
# 用法： powershell -ExecutionPolicy Bypass -File build-exe.ps1
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) {
    Write-Host '未找到 python，请先安装 Python 3.10+ 并加入 PATH。'
    exit 1
}
python -m PyInstaller --version 2>$null
if ($LASTEXITCODE -ne 0) {
    python -m pip install -q pyinstaller
}

python -m PyInstaller --noconfirm --clean --onefile --name jm2pdf `
  --add-data 'templates;templates' --collect-all jmcomic --exclude-module tkinter `
  --distpath dist --workpath build app.py

Write-Host ''
Write-Host ('完成： ' + (Join-Path $PSScriptRoot 'dist\jm2pdf.exe'))
