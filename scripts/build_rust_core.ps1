#Requires -Version 5.1
<#
    Zapret-Zen - build the native core module
    -----------------------------------------
    Builds the PyO3 extension (zapret-zen-core-py) in release mode and installs
    it into the repository virtual environment as zapret_zen_core.pyd, then
    checks that the module imports and prints its version.

    Usage (from the repository root):
        powershell -File scripts\build_rust_core.ps1

    The script stops with a clear error when .venv or cargo is missing, and when
    the build or the import check fails.
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = ''
)

$ErrorActionPreference = 'Stop'

function Fail([string]$Message) {
    throw "build_rust_core: $Message"
}

if (-not $RepoRoot) {
    $scriptDirectory = if ($PSScriptRoot) {
        $PSScriptRoot
    } else {
        Split-Path -Parent $MyInvocation.MyCommand.Path
    }
    $RepoRoot = Split-Path -Parent $scriptDirectory
}

$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path
$coreRoot = Join-Path $RepoRoot 'core-rs'
$manifestPath = Join-Path $coreRoot 'Cargo.toml'
$pythonExe = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$sitePackages = Join-Path $RepoRoot '.venv\Lib\site-packages'

if (-not (Test-Path -LiteralPath $pythonExe)) {
    Fail "virtual environment not found ($pythonExe). Create it first: python -m venv .venv; .venv\Scripts\pip install -e ."
}
if (-not (Test-Path -LiteralPath $sitePackages)) {
    Fail "site-packages not found ($sitePackages). The virtual environment looks incomplete; recreate it."
}
if (-not (Test-Path -LiteralPath $manifestPath)) {
    Fail "Rust workspace not found ($manifestPath). Run the script from a full repository checkout."
}

$cargo = Get-Command cargo -ErrorAction SilentlyContinue
if (-not $cargo) {
    Fail "cargo not found in PATH. Install Rust (https://rustup.rs) and reopen the terminal."
}

Write-Host 'Building zapret-zen-core-py (release, extension-module)...'
& cargo build --release --manifest-path $manifestPath -p zapret-zen-core-py --features extension-module
if ($LASTEXITCODE -ne 0) {
    Fail "cargo build failed with exit code $LASTEXITCODE."
}

$builtLibrary = Join-Path $coreRoot 'target\release\zapret_zen_core.dll'
if (-not (Test-Path -LiteralPath $builtLibrary)) {
    Fail "built library not found ($builtLibrary). Expected the cdylib named zapret_zen_core.dll."
}

$targetLibrary = Join-Path $sitePackages 'zapret_zen_core.pyd'
Copy-Item -LiteralPath $builtLibrary -Destination $targetLibrary -Force
Write-Host "Installed $targetLibrary"

$installedVersion = & $pythonExe -c "import zapret_zen_core; print(zapret_zen_core.__version__)"
if ($LASTEXITCODE -ne 0) {
    Fail "import check failed: '$pythonExe -c \"import zapret_zen_core\"' did not succeed."
}

Write-Host "zapret_zen_core $installedVersion is ready in $sitePackages"
Write-Host 'Enable the Rust path with ZAPRET_ZEN_CORE=rust.'
