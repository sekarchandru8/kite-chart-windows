# Builds "Kite Chart.exe" and its installer, Kite-Chart-Setup.exe, from the source.
#
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1 [-Out FOLDER] [-Iscc ISCC.exe]
#
# Needs Python 3.13, Rust (https://rustup.rs) and the Visual Studio C++ build
# tools. The result is the folder "Kite Chart" in -Out (default: beside the
# source folder); it runs on any 64-bit Windows 10 / 11 PC without them.
# Working files (about 1 GB) go to %LOCALAPPDATA%\KiteChartBuild, not here, so
# OneDrive doesn't sync them; that folder is safe to delete. The installer needs
# Inno Setup (https://jrsoftware.org); without it only the app is built.
param([string]$Out = "", [string]$Iscc = "")
$version = "1.0.0"
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
if (-not $Out) { $Out = Split-Path -Parent $root }
$work = Join-Path $env:LOCALAPPDATA "KiteChartBuild"
$py = Join-Path $work "venv\Scripts\python.exe"
$target = Join-Path $Out "Kite Chart"

function Invoke-Step([string]$What, [scriptblock]$Do) {
    Write-Host ">> $What"
    & $Do
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

# Only ever replace a folder that is an earlier build of this app.
if ((Test-Path $target) -and -not (Test-Path (Join-Path $target "_internal\build.json"))) {
    throw "$target exists and is not a Kite Chart build. Move it away first."
}

New-Item -ItemType Directory -Force $work | Out-Null
if (-not (Test-Path $py)) { Invoke-Step "Creating the build environment" { python -m venv (Join-Path $work "venv") } }
Invoke-Step "Installing libraries" {
    & $py -m pip install --quiet --disable-pip-version-check -r (Join-Path $root "app\requirements.txt") -r (Join-Path $PSScriptRoot "requirements-build.txt")
}

$env:CARGO_TARGET_DIR = Join-Path $work "target"
# Keep this PC's folder names (the user name) out of the compiled file.
$env:CARGO_ENCODED_RUSTFLAGS = "--remap-path-prefix=$env:USERPROFILE=home", "-Clink-arg=/PDBALTPATH:kitecore.pdb" -join [char]0x1f
$wheels = Join-Path $work "wheels"
if (Test-Path $wheels) { Remove-Item -Recurse -Force $wheels }
Invoke-Step "Building the Rust core" { & $py -m maturin build --release -m (Join-Path $root "kitecore\Cargo.toml") -i $py -o $wheels }
$wheel = (Get-ChildItem (Join-Path $wheels "kitecore-*.whl") | Select-Object -First 1).FullName
Invoke-Step "Installing the Rust core" { & $py -m pip install --quiet --disable-pip-version-check --no-deps --force-reinstall $wheel }

$info = Join-Path $work "build.json"
$json = @{ built = (Get-Date -Format "yyyy-MM-dd HH:mm")
           python = "$(& $py -c 'import platform; print(platform.python_version())')"
           rust = "$(rustc --version)" } | ConvertTo-Json
[IO.File]::WriteAllText($info, $json)      # UTF-8 without a BOM, also in Windows PowerShell 5
$env:KITE_BUILD_JSON = $info
$env:KITE_LICENSES = Join-Path $work "THIRD-PARTY-LICENSES.txt"
Invoke-Step "Collecting licences" { & $py (Join-Path $PSScriptRoot "licenses.py") (Join-Path $root "kitecore\Cargo.toml") $env:KITE_LICENSES }
Invoke-Step "Building Kite Chart.exe" {
    & $py -m PyInstaller --noconfirm --log-level WARN --distpath (Join-Path $work "dist") --workpath (Join-Path $work "pyinstaller") (Join-Path $PSScriptRoot "KiteChart.spec")
}

if (Test-Path $target) { Remove-Item -Recurse -Force $target }
Copy-Item -Recurse (Join-Path $work "dist\Kite Chart") $target
Write-Host "Done: $target\Kite Chart.exe"

if (-not $Iscc) { $Iscc = Get-Item "$env:LOCALAPPDATA\Programs\Inno Setup *\ISCC.exe", "$env:ProgramFiles\Inno Setup *\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup *\ISCC.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName }
if ($Iscc) {
    Invoke-Step "Building Kite-Chart-Setup.exe" { & $Iscc /Qp "/DAppDir=$target" "/DOutDir=$Out" "/DAppVer=$version" (Join-Path $PSScriptRoot "setup.iss") }
    Write-Host "Done: $Out\Kite-Chart-Setup.exe"
} else { Write-Host "Inno Setup not found: no installer built" }
