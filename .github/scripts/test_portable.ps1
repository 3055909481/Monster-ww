param(
  [string]$PackageRoot = 'pyappify_dist/Monster-ww',
  [int]$TimeoutSeconds = 90
)

# Start the packaged app with the bundled Python against the packaged working
# tree, using an isolated PATH so developer-installed DLLs cannot mask a broken
# bundle. This is the gate that catches obfuscation defects -- a stale
# `from ok import ...` compiled into a .pyd crashes exactly here, before the
# window appears, just as it does on a real user's machine.

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $PackageRoot).Path
$pythonw = Join-Path $root 'data/apps/Monster-ww/python/pythonw.exe'
$python = Join-Path $root 'data/apps/Monster-ww/python/python.exe'
$working = Join-Path $root 'data/apps/Monster-ww/working'
$mainScript = Join-Path $working 'main.py'

if (-not (Test-Path -LiteralPath $pythonw)) { throw "Bundled pythonw.exe missing: $pythonw" }
if (-not (Test-Path -LiteralPath $mainScript)) { throw "Packaged main.py missing: $mainScript" }
$runner = if (Test-Path -LiteralPath $python) { $python } else { $pythonw }

$buildRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../build'))
New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null
$stdout = Join-Path $buildRoot 'portable-smoke.stdout.log'
$stderr = Join-Path $buildRoot 'portable-smoke.stderr.log'
Remove-Item -LiteralPath $stdout, $stderr -Force -ErrorAction SilentlyContinue

$environmentNames = @('PATH', 'QT_QPA_PLATFORM', 'ONEDNN_MAX_CPU_ISA', 'OPENVINO_TELEMETRY_DISABLE')
$oldEnvironment = @{}
foreach ($name in $environmentNames) {
  $oldEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

$process = $null
try {
  # Deterministic pre-flight: import every module the framework loads at
  # startup. A compiled-in bad import fails here with a precise traceback,
  # faster and clearer than waiting for the GUI path.
  $preflight = @'
import importlib, sys
sys.path.insert(0, r"{working}")
# In the obfuscated build config.py is a .pyd, so read the registered module
# names from the imported config object rather than from source text.
import config as app_config
cfg = app_config.config
mods = set()
for key in ("onetime_tasks", "trigger_tasks", "custom_tabs"):
    for entry in cfg.get(key, []) or []:
        if isinstance(entry, (list, tuple)) and len(entry) >= 1 and isinstance(entry[0], str):
            mods.add(entry[0])
scene = cfg.get("scene")
if isinstance(scene, (list, tuple)) and len(scene) >= 1 and isinstance(scene[0], str):
    mods.add(scene[0])
my_app = cfg.get("my_app")
if isinstance(my_app, (list, tuple)) and len(my_app) >= 1 and isinstance(my_app[0], str):
    mods.add(my_app[0])
# Runtime deps that PyInstaller/pyappify cannot discover statically (loaded by
# importlib or only referenced from inside a C extension). Keep this list in
# sync with DYNAMIC_IMPORTS in tests/TestSourceWhitelist.py: a missing one here
# would only surface on a user's machine (e.g. win32timezone breaks COM task
# parsing -> schedule tab shows "Unknown" and tasks cannot be deleted).
dynamic_deps = (
    "win32timezone",
    "pynput.keyboard._win32", "pynput.mouse._win32", "pynput._util.win32",
)
failed = []
for m in sorted(mods):
    try:
        importlib.import_module(m)
    except Exception as e:
        failed.append((m, type(e).__name__, str(e)))
for m in dynamic_deps:
    try:
        importlib.import_module(m)
    except Exception as e:
        failed.append((m, type(e).__name__, str(e)))
if failed:
    for m, t, msg in failed:
        print(f"IMPORT_FAILED {m}: {t}: {msg}")
    sys.exit(2)
print(f"PREFLIGHT_OK imported {len(mods)} registered modules and {len(dynamic_deps)} dynamic deps")
'@ -replace '\{working\}', $working

  $probeOut = Join-Path $buildRoot 'portable-smoke.preflight.log'
  & $python -c $preflight *> $probeOut
  $probeText = Get-Content -LiteralPath $probeOut -Raw
  Write-Host $probeText
  if ($LASTEXITCODE -ne 0 -or $probeText -match 'IMPORT_FAILED') {
    throw "Packaged modules failed to import. See $probeOut"
  }

  # Isolated PATH + offscreen Qt keeps the smoke test independent of whatever
  # the runner has installed, and avoids opening a real window.
  $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
  $env:QT_QPA_PLATFORM = 'offscreen'
  $env:ONEDNN_MAX_CPU_ISA = 'AVX2'
  $env:OPENVINO_TELEMETRY_DISABLE = '1'

  $process = Start-Process -FilePath $runner `
    -ArgumentList "`"$mainScript`"" `
    -WorkingDirectory $working -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $stdout -RedirectStandardError $stderr

  $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
  do {
    Start-Sleep -Milliseconds 250
    $process.Refresh()
    [string]$output = Get-Content -LiteralPath $stdout -Raw -ErrorAction SilentlyContinue
    [string]$errors = Get-Content -LiteralPath $stderr -Raw -ErrorAction SilentlyContinue
    # Do NOT fail on a "Traceback" string in stderr: the framework logs caught
    # exceptions with stack traces (logger.error(..., exc_info=True)) during
    # normal startup. Only an actual process exit or a missing success signal
    # counts as failure. Surface stderr only when we are about to give up.
    # "Window has fully displayed" is emitted only after pyappify.upgrade()
    # inside showEvent, which can block on a network version check in CI.
    # "default ocr init end" is the reliable signal that the framework and
    # all compiled modules initialized successfully -- that is what this
    # smoke test verifies.
    if ($output -match 'default ocr init end') {
      Write-Host 'Portable smoke passed: framework and OCR initialized with an isolated PATH.'
      return
    }
    if ($process.HasExited) {
      throw "Packaged app exited during startup (code $($process.ExitCode)). stdout: $output`nstderr: $errors"
    }
  } while ((Get-Date) -lt $deadline)
  throw "Packaged app startup timed out after ${TimeoutSeconds}s. stdout: $output`nstderr: $errors"
} finally {
  if ($process -and -not $process.HasExited) {
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    $process.WaitForExit()
  }
  foreach ($name in $environmentNames) {
    [Environment]::SetEnvironmentVariable($name, $oldEnvironment[$name], 'Process')
  }
}
