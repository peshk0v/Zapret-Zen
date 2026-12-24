//! Windows update and rollback launchers.
//!
//! The running application cannot replace its own executable, so the actual
//! file swap is performed by a detached PowerShell script that waits for the
//! process to exit, replaces the install directory and relaunches the app.

use std::path::Path;
#[cfg(any(windows, test))]
use std::path::PathBuf;

const APPLY_TEMPLATE: &str = r##"$ErrorActionPreference = 'SilentlyContinue'
$pidToWait = {{PID}}
$src = '{{SRC}}'
$dst = '{{DST}}'
$launch = '{{LAUNCH}}'
$tempRoot = '{{TEMP_ROOT}}'
$logPath = '{{LOG_PATH}}'
$preserve = @('data', 'mods', 'configs', 'cache', 'logs', 'backups', 'portable.flag')
Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] updater started')

function Remove-PathRobust([string]$targetPath) {
  if (-not (Test-Path $targetPath)) { return $true }
  for ($i = 0; $i -lt 6; $i++) {
    try {
      attrib -r -s -h $targetPath /s /d *> $null
    } catch {}
    try {
      Remove-Item $targetPath -Recurse -Force -ErrorAction Stop
      return $true
    } catch {
      Start-Sleep -Milliseconds 300
    }
  }
  $quarantineRoot = Join-Path $env:TEMP 'zapret_zen_update_quarantine'
  New-Item -ItemType Directory -Path $quarantineRoot -Force | Out-Null
  $moved = Join-Path $quarantineRoot ((Split-Path $targetPath -Leaf) + '_' + [guid]::NewGuid().ToString('N'))
  try {
    Move-Item $targetPath $moved -Force -ErrorAction Stop
    return $true
  } catch {
    return $false
  }
}

function Add-UpdateLog([string]$message) {
  try {
    Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] ' + $message)
  } catch {}
}

function Get-PythonRuntimeDlls([string]$dir) {
  return @(Get-ChildItem -LiteralPath $dir -File -Force -Filter 'python3*.dll' -ErrorAction SilentlyContinue)
}

function Test-StandalonePayload([string]$sourceDir) {
  $exe = Test-Path (Join-Path $sourceDir 'zapret_zen.exe')
  $python = (Test-Path (Join-Path $sourceDir 'python3.dll')) -and
            (@(Get-PythonRuntimeDlls $sourceDir).Count -gt 0)
  $rust = Test-Path (Join-Path $sourceDir 'zapret-zen-core.exe')
  return $exe -and ($python -or $rust)
}

function Test-InstalledStandalone([string]$targetDir) {
  $exe = Test-Path (Join-Path $targetDir 'zapret_zen.exe')
  $python = (Test-Path (Join-Path $targetDir 'python3.dll')) -and
            (@(Get-PythonRuntimeDlls $targetDir).Count -gt 0)
  $rust = Test-Path (Join-Path $targetDir 'zapret-zen-core.exe')
  return $exe -and ($python -or $rust)
}

function Is-Preserved([string]$name) {
  if ($preserve -contains $name) { return $true }
  return $name.StartsWith('unins000')
}

function Clean-Replace([string]$sourceDir, [string]$targetDir) {
  New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
  Get-ChildItem -LiteralPath $targetDir -Force -ErrorAction SilentlyContinue | ForEach-Object {
    if (Is-Preserved $_.Name) { return }
    if (-not (Remove-PathRobust $_.FullName)) {
      Add-UpdateLog ('stale item NOT removed from target: ' + $_.FullName)
    }
  }
  Get-ChildItem -LiteralPath $sourceDir -Force -ErrorAction SilentlyContinue | ForEach-Object {
    if (Is-Preserved $_.Name) { return }
    $dest = Join-Path $targetDir $_.Name
    try {
      if ($_.PSIsContainer) {
        Copy-Item $_.FullName $dest -Recurse -Force -ErrorAction Stop
      } else {
        Copy-Item $_.FullName $dest -Force -ErrorAction Stop
      }
    } catch {
      Add-UpdateLog ('copy failed: ' + $_.FullName + ' -> ' + $dest + ' | ' + $_.Exception.Message)
    }
  }
}

for ($i = 0; $i -lt 40; $i++) {
  if (-not (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 250
}

if (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) {
  Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] forcing old process stop')
  Stop-Process -Id $pidToWait -Force -ErrorAction SilentlyContinue
  for ($i = 0; $i -lt 20; $i++) {
    if (-not (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 250
  }
}

# sc.exe, not sc: in PowerShell sc is an alias for Set-Content, which created a
# file named "stop"/"delete" instead of managing the service.
try { sc.exe stop zapret *> $null } catch {}
try { sc.exe delete zapret *> $null } catch {}
foreach ($image in @('zapret_zen.exe', 'TgWsProxy_windows.exe', 'tg-ws-proxy-rs.exe', 'winws2.exe', 'winws.exe', 'zapret-zen-core.exe')) {
  try { taskkill /F /T /IM $image *> $null } catch {}
}
try { sc.exe stop zapret2 *> $null } catch {}
try { sc.exe delete zapret2 *> $null } catch {}

New-Item -ItemType Directory -Path $dst -Force | Out-Null
Add-UpdateLog ('preserved items are kept in place: ' + (($preserve + @('unins000.*')) -join ', '))

$sourceIsStandalone = Test-StandalonePayload $src
if ($sourceIsStandalone) {
  Add-UpdateLog 'standalone payload detected: performing full clean replacement of the install directory'
} else {
  Add-UpdateLog 'payload not recognized as standalone; still performing full clean replacement'
}

Clean-Replace $src $dst
Add-UpdateLog 'install directory fully replaced (old runtime files removed, new payload copied)'

$runtimeRetry = @('_internal')
$runtimeRetry += @('zapret_zen.exe', 'python3.dll')
$runtimeRetry += @(Get-PythonRuntimeDlls $src | ForEach-Object { $_.Name })

if ($sourceIsStandalone -and -not (Test-InstalledStandalone $dst)) {
  Add-UpdateLog 'standalone validation failed after clean replace, retrying top-level runtime files'
  foreach ($fileName in $runtimeRetry) {
    $sourceFile = Join-Path $src $fileName
    $targetFile = Join-Path $dst $fileName
    if (Test-Path $sourceFile) {
      [void](Remove-PathRobust $targetFile)
      try {
        if (Test-Path $sourceFile -PathType Container) {
          New-Item -ItemType Directory -Path $targetFile -Force | Out-Null
          Copy-Item (Join-Path $sourceFile '*') $targetFile -Recurse -Force -ErrorAction Stop
        } else {
          New-Item -ItemType Directory -Path (Split-Path $targetFile -Parent) -Force | Out-Null
          Copy-Item $sourceFile $targetFile -Force -ErrorAction Stop
        }
        Add-UpdateLog ('runtime item copied: ' + $fileName)
      } catch {
        Add-UpdateLog ('runtime item copy failed: ' + $fileName + ' | ' + $_.Exception.Message)
      }
    }
  }
}

if ($sourceIsStandalone -and -not (Test-InstalledStandalone $dst)) {
  Add-UpdateLog 'standalone validation failed, aborting relaunch to avoid broken install'
  Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
  exit 2
}

Start-Sleep -Milliseconds 400

$qpaPlugin = Get-ChildItem -LiteralPath $dst -File -Recurse -ErrorAction SilentlyContinue |
             Where-Object { $_.Name -eq 'qwindows.dll' -and (Split-Path $_.DirectoryName -Leaf) -eq 'platforms' } |
             Select-Object -First 1
$needsQt = Test-Path (Join-Path $dst 'python3.dll')
if ($needsQt -and -not $qpaPlugin) {
  Add-UpdateLog 'ERROR: Qt Windows platform plugin (platforms/qwindows.dll) missing after update'
  Start-Process -FilePath (Join-Path $dst 'zapret_zen.exe') -WorkingDirectory $dst
  Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
  exit 3
}
Add-UpdateLog ('Qt platform plugin found: ' + $qpaPlugin.FullName)

$launch = Join-Path $dst 'zapret_zen.exe'
Start-Process -FilePath $launch -WorkingDirectory $dst
Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] relaunched app')
Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
Remove-Item '{{SELF_DELETE}}' -Force -ErrorAction SilentlyContinue"##;

const ROLLBACK_TEMPLATE: &str = r##"$ErrorActionPreference = 'SilentlyContinue'
$pidToWait = {{PID}}
$src = '{{SRC}}'
$dst = '{{DST}}'
$logPath = '{{LOG_PATH}}'
$statePath = '{{STATE_PATH}}'
$preserve = @('data', 'mods', 'configs', 'cache', 'logs', 'backups', 'portable.flag')

function Add-RbLog([string]$message) {
  try { Add-Content -LiteralPath $logPath -Value ('[' + (Get-Date -Format s) + '] ' + $message) } catch {}
}
function Remove-PathRobust([string]$targetPath) {
  if (-not (Test-Path $targetPath)) { return $true }
  for ($i = 0; $i -lt 6; $i++) {
    try { attrib -r -s -h $targetPath /s /d *> $null } catch {}
    try { Remove-Item $targetPath -Recurse -Force -ErrorAction Stop; return $true } catch { Start-Sleep -Milliseconds 300 }
  }
  return $false
}
function Is-Preserved([string]$name) {
  if ($preserve -contains $name) { return $true }
  return $name.StartsWith('unins000')
}
function Get-PythonRuntimeDlls([string]$dir) {
  return @(Get-ChildItem -LiteralPath $dir -File -Force -Filter 'python3*.dll' -ErrorAction SilentlyContinue)
}
function Test-InstalledStandalone([string]$targetDir) {
  $exe = Test-Path (Join-Path $targetDir 'zapret_zen.exe')
  $python = (Test-Path (Join-Path $targetDir 'python3.dll')) -and
            (@(Get-PythonRuntimeDlls $targetDir).Count -gt 0)
  $rust = Test-Path (Join-Path $targetDir 'zapret-zen-core.exe')
  return $exe -and ($python -or $rust)
}

Add-RbLog 'rollback started'

for ($i = 0; $i -lt 40; $i++) {
  if (-not (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 250
}
if (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) {
  Add-RbLog 'forcing broken process stop'
  Stop-Process -Id $pidToWait -Force -ErrorAction SilentlyContinue
  Start-Sleep -Milliseconds 500
}
try { sc.exe stop zapret *> $null } catch {}
try { sc.exe delete zapret *> $null } catch {}
foreach ($image in @('zapret_zen.exe', 'TgWsProxy_windows.exe', 'tg-ws-proxy-rs.exe', 'winws2.exe', 'winws.exe', 'zapret-zen-core.exe')) {
  try { taskkill /F /T /IM $image *> $null } catch {}
}
try { sc.exe stop zapret2 *> $null } catch {}
try { sc.exe delete zapret2 *> $null } catch {}

if (-not (Test-Path $src)) {
  Add-RbLog ('ERROR: backup payload missing: ' + $src)
  exit 2
}

New-Item -ItemType Directory -Path $dst -Force | Out-Null
# Full replacement: remove everything not preserved, then copy the backup payload.
Get-ChildItem -LiteralPath $dst -Force -ErrorAction SilentlyContinue | ForEach-Object {
  if (Is-Preserved $_.Name) { return }
  [void](Remove-PathRobust $_.FullName)
}
Get-ChildItem -LiteralPath $src -Force -ErrorAction SilentlyContinue | ForEach-Object {
  if (Is-Preserved $_.Name) { return }
  $dest = Join-Path $dst $_.Name
  try {
    if ($_.PSIsContainer) { Copy-Item $_.FullName $dest -Recurse -Force -ErrorAction Stop }
    else { Copy-Item $_.FullName $dest -Force -ErrorAction Stop }
  } catch { Add-RbLog ('copy failed: ' + $_.FullName + ' | ' + $_.Exception.Message) }
}
Add-RbLog 'install directory restored from backup'

if (-not (Test-InstalledStandalone $dst)) {
  Add-RbLog 'standalone validation failed after restore'
  exit 3
}

# Mark the rollback as done so the next start is a normal one.
try {
  $state = @{ phase = 'rolled_back'; rolled_back_at = (Get-Date -Format s) } | ConvertTo-Json
  Set-Content -LiteralPath $statePath -Value $state -Encoding UTF8
} catch {}

Start-Sleep -Milliseconds 300
$launch = Join-Path $dst 'zapret_zen.exe'
Start-Process -FilePath $launch -WorkingDirectory $dst
Add-RbLog 'restored app relaunched'
Remove-Item '{{SELF_DELETE}}' -Force -ErrorAction SilentlyContinue"##;

fn ps_escape(value: &str) -> String {
    value.replace('\'', "''")
}

fn render(template: &str, values: &[(&str, String)]) -> String {
    let mut text = template.to_string();
    for (key, value) in values {
        text = text.replace(&format!("{{{{{key}}}}}"), &ps_escape(value));
    }
    text
}

/// Render the apply script for tests and for [`spawn_apply`].
pub fn render_apply(
    parent_pid: u32,
    source: &Path,
    install_root: &Path,
    launch: &Path,
    temp_root: &Path,
    log_path: &Path,
    script_path: &Path,
) -> String {
    render(
        APPLY_TEMPLATE,
        &[
            ("PID", parent_pid.to_string()),
            ("SRC", source.display().to_string()),
            ("DST", install_root.display().to_string()),
            ("LAUNCH", launch.display().to_string()),
            ("TEMP_ROOT", temp_root.display().to_string()),
            ("LOG_PATH", log_path.display().to_string()),
            ("SELF_DELETE", script_path.display().to_string()),
        ],
    )
}

/// Render the rollback script for tests and for [`spawn_rollback`].
pub fn render_rollback(
    parent_pid: u32,
    payload: &Path,
    install_root: &Path,
    log_path: &Path,
    state_path: &Path,
    script_path: &Path,
) -> String {
    render(
        ROLLBACK_TEMPLATE,
        &[
            ("PID", parent_pid.to_string()),
            ("SRC", payload.display().to_string()),
            ("DST", install_root.display().to_string()),
            ("LOG_PATH", log_path.display().to_string()),
            ("STATE_PATH", state_path.display().to_string()),
            ("SELF_DELETE", script_path.display().to_string()),
        ],
    )
}

#[cfg(any(windows, test))]
fn script_artifact_paths(root: &Path, name: &str) -> (PathBuf, PathBuf) {
    let script_name = if name.to_ascii_lowercase().ends_with(".ps1") {
        name.to_string()
    } else {
        format!("{name}.ps1")
    };
    let script_path = root.join(&script_name);
    let stem = script_path
        .file_stem()
        .map(|value| value.to_string_lossy().into_owned())
        .unwrap_or(script_name);
    let launcher_path = root.join(format!("{stem}.cmd"));
    (script_path, launcher_path)
}

#[cfg(windows)]
fn launch_windows_script(name: &str, script: &str, cwd: &Path) -> Result<u32, String> {
    let root = zen_platform::process::update_temp_dir();
    std::fs::create_dir_all(&root).map_err(|error| error.to_string())?;
    let (script_path, launcher_path) = script_artifact_paths(&root, name);
    std::fs::write(&script_path, script).map_err(|error| error.to_string())?;
    let launcher = format!(
        "@echo off\r\nstart \"\" /min powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"{}\"\r\nexit /b 0\r\n",
        script_path.display()
    );
    std::fs::write(&launcher_path, launcher).map_err(|error| error.to_string())?;
    match zen_platform::process::spawn_detached_cmd(&launcher_path, cwd) {
        Ok(pid) => Ok(pid),
        Err(error) => {
            let _ = std::fs::remove_file(&script_path);
            let _ = std::fs::remove_file(&launcher_path);
            Err(error.to_string())
        }
    }
}

/// Spawn the PowerShell updater for a prepared Windows payload.
#[cfg(windows)]
pub fn spawn_apply(
    parent_pid: u32,
    source: &Path,
    install_root: &Path,
    launch: &Path,
    temp_root: &Path,
) -> Result<u32, String> {
    let root = zen_platform::process::update_temp_dir();
    std::fs::create_dir_all(&root).map_err(|error| error.to_string())?;
    let stamp = zen_supervisor_stamp();
    let script_path = root.join(format!("apply_update_{stamp}.ps1"));
    let log_path = root.join(format!("apply_update_{stamp}.log"));
    let script = render_apply(
        parent_pid,
        source,
        install_root,
        launch,
        temp_root,
        &log_path,
        &script_path,
    );
    let name = format!("apply_update_{stamp}.ps1");
    launch_windows_script(&name, &script, install_root)
}

/// Spawn the PowerShell rollback for a backup payload.
#[cfg(windows)]
pub fn spawn_rollback(
    parent_pid: u32,
    payload: &Path,
    install_root: &Path,
    state_path: &Path,
) -> Result<u32, String> {
    let root = zen_platform::process::update_temp_dir();
    std::fs::create_dir_all(&root).map_err(|error| error.to_string())?;
    let stamp = zen_supervisor_stamp();
    let script_path = root.join(format!("rollback_{stamp}.ps1"));
    let log_path = root.join(format!("rollback_{stamp}.log"));
    let script = render_rollback(
        parent_pid,
        payload,
        install_root,
        &log_path,
        state_path,
        &script_path,
    );
    let name = format!("rollback_{stamp}.ps1");
    launch_windows_script(&name, &script, install_root)
}

#[cfg(windows)]
fn zen_supervisor_stamp() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis())
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn render_replaces_placeholders_and_escapes_quotes() {
        let text = render(
            "pid={{PID}} src='{{SRC}}'",
            &[
                ("PID", "42".to_string()),
                ("SRC", "C:\\o'brien\\app".to_string()),
            ],
        );
        assert_eq!(text, "pid=42 src='C:\\o''brien\\app'");
    }

    #[test]
    fn apply_script_keeps_preserved_names() {
        let script = render_apply(
            7,
            Path::new("C:/tmp/src"),
            Path::new("C:/app"),
            Path::new("C:/app/zapret_zen.exe"),
            Path::new("C:/tmp/root"),
            Path::new("C:/tmp/log"),
            Path::new("C:/tmp/script.ps1"),
        );
        assert!(script.contains(
            "$preserve = @('data', 'mods', 'configs', 'cache', 'logs', 'backups', 'portable.flag')"
        ));
        assert!(script.contains("$pidToWait = 7"));
        assert!(script.contains("'C:/app/zapret_zen.exe'"));
    }

    #[test]
    fn script_artifacts_use_ps1_and_matching_launcher() {
        let root = Path::new("C:/tmp");
        let (script_path, launcher_path) = script_artifact_paths(root, "apply_update_123");
        assert_eq!(script_path, root.join("apply_update_123.ps1"));
        assert_eq!(launcher_path, root.join("apply_update_123.cmd"));
        let (script_path, launcher_path) = script_artifact_paths(root, "rollback_456.ps1");
        assert_eq!(script_path, root.join("rollback_456.ps1"));
        assert_eq!(launcher_path, root.join("rollback_456.cmd"));
    }

    #[test]
    fn rollback_script_marks_rolled_back() {
        let script = render_rollback(
            7,
            Path::new("C:/app/backups/update/x/payload"),
            Path::new("C:/app"),
            Path::new("C:/tmp/log"),
            Path::new("C:/app/cache/update_state.json"),
            Path::new("C:/tmp/script.ps1"),
        );
        assert!(script.contains("phase = 'rolled_back'"));
        assert!(script.contains("update_state.json"));
    }
}
