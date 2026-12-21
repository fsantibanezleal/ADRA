# Create the local venv and install ADRA (editable) with dev deps. Offline-ready.
#
# -Notebooks builds the notebook environment instead: its own venv with the pins of
# notebooks/requirements.txt (the published adra package, never this checkout), which
# scripts/run_notebooks.py runs from .venv-notebooks. -NotebooksVenv PATH builds the venv at
# PATH (outside the repository) and links .venv-notebooks to it; -Python EXE names the
# interpreter that creates the venv (default: py -3.12).
param(
    [switch]$Notebooks,
    [string]$NotebooksVenv = "",
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
if ($Notebooks) {
    $link = Join-Path (Get-Location) ".venv-notebooks"
    $target = if ($NotebooksVenv) { [System.IO.Path]::GetFullPath($NotebooksVenv) } else { $link }
    $venvPython = Join-Path $target "Scripts\python.exe"
    if (-not (Test-Path $venvPython)) {
        if ($Python) { & $Python -m venv $target } else { py -3.12 -m venv $target }
        if ($LASTEXITCODE -ne 0) { throw "creating the notebook venv failed" }
    }
    if ($NotebooksVenv -and -not (Test-Path $link)) {
        New-Item -ItemType Junction -Path $link -Target $target | Out-Null
    }
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "upgrading pip in the notebook venv failed" }
    & $venvPython -m pip install -r notebooks/requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "installing notebooks/requirements.txt failed" }
    Write-Host "Notebook environment ready. Run: python scripts/run_notebooks.py"
    exit 0
}
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Write-Host "ADRA ready (offline, no key needed). Run: .\scripts\test.ps1  or  .\scripts\demo.ps1"
