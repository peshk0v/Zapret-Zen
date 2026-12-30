param(
    [string]$Python = ".\.venv\Scripts\python.exe",
    [string]$OutputDir = "dist_nuitka",
    [ValidateSet("zig", "msvc", "mingw")]
    [string]$Compiler = "msvc",
    [ValidateSet("", "depends", "windepends")]
    [string]$DependencyTool = "",
    [string]$Version = "",
    [string]$Channel = "development"
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$PythonExe = $Python

$coreRoot = Join-Path $root 'core-rs'
$coreManifest = Join-Path $coreRoot 'Cargo.toml'
$rustDll = Join-Path $coreRoot 'target\release\zapret_zen_core.dll'
$rustSidecar = Join-Path $coreRoot 'target\release\zapret-zen-core.exe'

function Build-RustCore {
    $cargo = Get-Command cargo -ErrorAction SilentlyContinue
    $rustc = Get-Command rustc -ErrorAction SilentlyContinue
    if (-not $cargo -or -not $rustc) {
        throw 'Rust toolchain not found (cargo/rustc). Install Rust from https://rustup.rs; Windows builds ship the Rust core.'
    }
    if (-not (Test-Path -LiteralPath $coreManifest)) {
        throw "Rust workspace not found: $coreManifest"
    }
    $pythonArch = (& $PythonExe -c "import platform; print(platform.machine())" | Select-Object -First 1)
    $pythonArch = "$pythonArch".Trim()
    $hostArch = "$env:PROCESSOR_ARCHITECTURE"
    Write-Host "Python architecture: $pythonArch (host: $hostArch)"
    if (($hostArch -match 'ARM64') -and ($pythonArch -notmatch 'ARM64|aarch64')) {
        throw "The ARM64 build needs an ARM64 Python interpreter for the PyO3 module (got $pythonArch)."
    }
    $env:PYO3_PYTHON = $PythonExe
    Write-Host 'Building the Rust core (PyO3 extension, release)...'
    & $cargo.Source build --release --manifest-path $coreManifest -p zapret-zen-core-py --features extension-module
    if ($LASTEXITCODE -ne 0) { throw "cargo build zapret-zen-core-py failed with exit code $LASTEXITCODE" }
    Write-Host 'Building the Rust sidecar (zen-core-cli, release)...'
    & $cargo.Source build --release --manifest-path $coreManifest -p zen-core-cli
    if ($LASTEXITCODE -ne 0) { throw "cargo build zen-core-cli failed with exit code $LASTEXITCODE" }
    foreach ($artifact in @($rustDll, $rustSidecar)) {
        if (-not (Test-Path -LiteralPath $artifact)) { throw "Rust artifact not found: $artifact" }
    }
    $sitePackages = (& $PythonExe -c "import sysconfig; print(sysconfig.get_paths()['purelib'])" | Select-Object -First 1)
    if (-not $sitePackages) { throw "Cannot resolve site-packages for $PythonExe" }
    $sitePackages = "$sitePackages".Trim()
    Copy-Item -LiteralPath $rustDll -Destination (Join-Path $sitePackages 'zapret_zen_core.pyd') -Force
    Write-Host "Installed zapret_zen_core.pyd into $sitePackages"
}

if (-not $Version) {
    $Version = & $PythonExe -c "import sys; sys.path.insert(0,'src'); from zapret_zen import __version__; print(__version__)"
} else {
    $initPy = Join-Path $root "src" "zapret_zen" "__init__.py"
    $content = Get-Content $initPy -Raw -Encoding UTF8
    $content = $content -replace '(?<=__version__\s*=\s*")[^"]*', $Version
    Set-Content $initPy -NoNewLine -Encoding UTF8 -Value $content
    Write-Host "Injected version $Version into $initPy"
}
$nuitkaVersion = & $PythonExe -c "import re; m=re.search(r'^(\d+(?:\.\d+)*)','$Version'.strip()); parts=tuple(int(x) for x in (m.group(1) if m else '0').split('.')[:4]); print('.'.join(str(p) for p in parts))"

& $PythonExe scripts\set_build_channel.py --channel $Channel --arch "$env:PROCESSOR_ARCHITECTURE"
if ($LASTEXITCODE -ne 0) { throw "set_build_channel.py failed for channel $Channel" }
$brandName = & $PythonExe -c "import sys; sys.path.insert(0,'src'); from zapret_zen import branding; print(branding.application_name(branding.normalize_channel(sys.argv[1])))" $Channel
if ($LASTEXITCODE -ne 0) { throw "cannot resolve branding for channel $Channel" }
$brandName = "$brandName".Trim()
Write-Host "Application branding: $brandName (channel $Channel)"

& $PythonExe scripts\sync_app_icon.py
if ($LASTEXITCODE -ne 0) { throw "sync_app_icon.py failed with exit code $LASTEXITCODE" }

# tg-ws-proxy-rs: the Rust proxy used by the core. Windows x64 builds ship the
# upstream binary; arm64 has no upstream asset yet and keeps the Python worker.
$tgRsVersion = "v2.8.3"
$tgRsTarget = Join-Path $root "runtime" "tg-ws-proxy-rs.exe"
if (($env:PROCESSOR_ARCHITECTURE -notmatch "ARM64") -and -not (Test-Path $tgRsTarget)) {
    try {
        $tgRsZip = Join-Path $env:TEMP "tg-ws-proxy-rs.zip"
        $tgRsDir = Join-Path $env:TEMP "tg-ws-proxy-rs"
        Invoke-WebRequest -Uri "https://github.com/valnesfjord/tg-ws-proxy-rs/releases/download/$tgRsVersion/tg-ws-proxy-x86_64-pc-windows-gnu.zip" -OutFile $tgRsZip
        if (Test-Path $tgRsDir) { Remove-Item $tgRsDir -Recurse -Force }
        Expand-Archive -Path $tgRsZip -DestinationPath $tgRsDir -Force
        $tgRsBinary = Get-ChildItem $tgRsDir -Recurse -File -Filter "tg-ws-proxy.exe" | Select-Object -First 1
        if ($tgRsBinary) {
            Copy-Item $tgRsBinary.FullName $tgRsTarget -Force
            Write-Host "Bundled tg-ws-proxy-rs $tgRsVersion"
        }
    }
    catch {
        Write-Warning "tg-ws-proxy-rs download failed; Python worker fallback will be used: $_"
    }
}
$stagingRoot = Join-Path $root ".nuitka_staging"
$runtimeStage = Join-Path $stagingRoot "runtime"

if (Test-Path $stagingRoot) {
    Remove-Item $stagingRoot -Recurse -Force
}

New-Item -ItemType Directory -Path $runtimeStage -Force | Out-Null

$excludeDirNames = @(".git", ".github", "__pycache__", ".mypy_cache", ".pytest_cache")
$excludeFilePatterns = @("*.pyc", "*.pyo")

Get-ChildItem (Join-Path $root "runtime") -Force | ForEach-Object {
    $name = $_.Name
    if ($excludeDirNames -contains $name) {
        return
    }
    $destination = Join-Path $runtimeStage $name
    if ($_.PSIsContainer) {
        Copy-Item $_.FullName $destination -Recurse -Force
    }
    else {
        Copy-Item $_.FullName $destination -Force
    }
}

foreach ($excludeDirName in $excludeDirNames) {
    Get-ChildItem $runtimeStage -Recurse -Directory -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -eq $excludeDirName } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

foreach ($pattern in $excludeFilePatterns) {
    Get-ChildItem $runtimeStage -Recurse -File -Force -Filter $pattern -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

# Strategies live in the repository root `strategies/`; ship the whole tree.
$strategiesSource = Join-Path $root "strategies"
if (Test-Path $strategiesSource) {
    Copy-Item -LiteralPath $strategiesSource -Destination (Join-Path $stagingRoot "strategies") -Recurse -Force
}

# tg-ws-proxy keeps its bridge domain list under .github/ and tg_proxy_tuner reads it as the
# offline fallback, so put that single data file back after the .github cleanup.
$cfDomainsSource = Join-Path $root "runtime" "tg-ws-proxy" ".github" "cfproxy-domains.txt"
if (Test-Path $cfDomainsSource) {
    $cfDomainsTarget = Join-Path $runtimeStage "tg-ws-proxy" ".github" "cfproxy-domains.txt"
    New-Item -ItemType Directory -Path (Split-Path -Parent $cfDomainsTarget) -Force | Out-Null
    Copy-Item -LiteralPath $cfDomainsSource -Destination $cfDomainsTarget -Force
}


$nuitkaArgs = @(
  "-m", "nuitka",
  "--standalone",
  "--assume-yes-for-downloads",
  "--no-deployment-flag=self-execution",
  "--enable-plugin=pyside6",
  "--windows-console-mode=disable",
  "--windows-icon-from-ico=ui_assets\icons\app_shell.ico",
  '--company-name=peshk0v',
  "--product-name=$brandName",
  "--file-version=$nuitkaVersion",
  "--product-version=$nuitkaVersion",
  "--file-description=$brandName",
  '--copyright=peshk0v',
  "--output-dir=$OutputDir",
  "--output-filename=zapret_zen.exe",
  "--include-data-dir=sample_data=sample_data",
  "--include-data-dir=ui_assets=ui_assets",
  "--include-data-dir=themes=themes",
  "--include-data-dir=src\zapret_zen\translations=_internal\zapret_zen\translations",
  "--include-package=certifi",
  "--include-package-data=certifi",
"--nofollow-import-to=tkinter",
  "--remove-output",
  "src\zapret_zen\main.py"
)

# Every --include-package above must be importable in the build interpreter.
# Verify that here so a missing dependency fails with a clear message instead
# of a cryptic Nuitka error.
$missingPackages = @()
foreach ($flag in $nuitkaArgs) {
    if ($flag -notlike "--include-package=*") {
        continue
    }
    $packageName = $flag.Substring("--include-package=".Length)
    & $PythonExe -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$packageName') else 1)"
    if ($LASTEXITCODE -ne 0) {
        $missingPackages += $packageName
    }
}
if ($missingPackages.Count -gt 0) {
    throw "Explicitly included packages are not importable in the build interpreter: $($missingPackages -join ', '). Add them to [project.dependencies] in pyproject.toml."
}

Build-RustCore

if ($DependencyTool -eq "windepends") {
    $nuitkaArgs = $nuitkaArgs[0..($nuitkaArgs.Length - 2)] + @("--experimental=force-dependencies-windepends", "src\zapret_zen\main.py")
}

if ($Compiler -eq "zig") {
    $nuitkaArgs = @("-m", "nuitka", "--zig") + $nuitkaArgs[2..($nuitkaArgs.Length - 1)]
} elseif ($Compiler -eq "mingw") {
    $nuitkaArgs = @("-m", "nuitka", "--mingw64") + $nuitkaArgs[2..($nuitkaArgs.Length - 1)]
} else {
    $nuitkaArgs = @("-m", "nuitka", "--msvc=latest") + $nuitkaArgs[2..($nuitkaArgs.Length - 1)]
}

& $Python @nuitkaArgs
if ($LASTEXITCODE -ne 0) { throw "Nuitka app build failed with exit code $LASTEXITCODE" }

$distDir = Get-ChildItem -Path $OutputDir -Directory -Filter "*.dist" | Select-Object -First 1
if (-not $distDir) {
    throw "Nuitka output directory (*.dist) not found in $OutputDir"
}

$distRoot = $distDir.FullName
Copy-Item -LiteralPath $rustDll -Destination (Join-Path $distRoot 'zapret_zen_core.pyd') -Force
Copy-Item -LiteralPath $rustSidecar -Destination (Join-Path $distRoot 'zapret-zen-core.exe') -Force
Write-Host 'Rust core included: zapret_zen_core.pyd, zapret-zen-core.exe'

$runtimeTarget = Join-Path $distDir.FullName "runtime"
if (Test-Path $runtimeTarget) {
    Remove-Item $runtimeTarget -Recurse -Force
}
Copy-Item $runtimeStage $runtimeTarget -Recurse -Force

$strategiesStage = Join-Path $stagingRoot "strategies"
$strategiesTarget = Join-Path $distDir.FullName "strategies"
if (Test-Path $strategiesStage) {
    if (Test-Path $strategiesTarget) {
        Remove-Item $strategiesTarget -Recurse -Force
    }
    Copy-Item $strategiesStage $strategiesTarget -Recurse -Force
}

# Лицензии и уведомления сторонних компонентов едут рядом с exe.
foreach ($name in @('LICENSE', 'THIRD_PARTY_NOTICES.md')) {
    $source = Join-Path $root $name
    if (Test-Path $source) {
        Copy-Item -LiteralPath $source -Destination (Join-Path $distDir.FullName $name) -Force
    }
}
$licensesSource = Join-Path $root 'third-party-licenses'
$licensesTarget = Join-Path $distDir.FullName 'third-party-licenses'
if (Test-Path $licensesSource) {
    if (Test-Path $licensesTarget) {
        Remove-Item $licensesTarget -Recurse -Force
    }
    Copy-Item -LiteralPath $licensesSource -Destination $licensesTarget -Recurse -Force
}

$qpaPlugin = Get-ChildItem $distDir.FullName -Recurse -File -Filter 'qwindows.dll' -ErrorAction SilentlyContinue |
    Where-Object { $_.DirectoryName -match '\\platforms$' } |
    Select-Object -First 1
if (-not $qpaPlugin) {
    throw "Qt Windows platform plugin (platforms\qwindows.dll) missing in Nuitka output; the translucent window would not composite correctly"
}
Write-Host "Qt Windows platform plugin present at: $($qpaPlugin.FullName)"

if (Test-Path $stagingRoot) {
    Remove-Item $stagingRoot -Recurse -Force
}
