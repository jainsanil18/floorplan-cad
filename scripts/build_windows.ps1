# Build everything for Windows on a Windows PC (the native twin of scripts/build_windows_all.sh):
#   dist-win\FloorplanCAD.exe                        the command-line program (what the Claude extension runs)
#   dist-win\FloorplanCAD-<version>-win32.mcpb       the Claude Desktop extension
#   dist-win-app\FloorplanCAD\Floorplan CAD.exe      the app (its own window) and floorplan-cad.exe beside it
#   dist-win-app\FloorplanCAD-<version>-Setup.exe    the installer for the app (needs NSIS: winget install NSIS.NSIS)
# Run in PowerShell from the project folder:
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1 [-Fast] [-Clean] [-NoTest]
#   -Fast    quick installer compression (zlib): a bigger Setup.exe, minutes sooner. For test builds, not releases.
#   -Clean   start PyInstaller from scratch. By default its work folder (build\win) is kept, so a rebuild reuses
#            what has not changed; use -Clean for a release, or when a build behaves oddly.
#   -NoTest  skip the tests. Otherwise they run (in parallel, pytest -n auto) while PyInstaller builds.
param([switch]$Fast, [switch]$Clean, [switch]$NoTest)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$T0 = Get-Date
function Step($m) { Write-Host ("[{0:n0}s] {1}" -f ((Get-Date) - $T0).TotalSeconds, $m) }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (Python package manager) from astral.sh ..."
    powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
$nsis = @("${env:ProgramFiles(x86)}\NSIS\makensis.exe", "$env:ProgramFiles\NSIS\makensis.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $nsis -and (Get-Command makensis -ErrorAction SilentlyContinue)) { $nsis = (Get-Command makensis).Source }
$V = (Select-String -Path floorplan\app.py -Pattern '^VERSION = "(.*)"').Matches[0].Groups[1].Value
$env:PYTHONUTF8 = "1"

Step "version ${V}: packages"
# one sync for both groups up front, then --no-sync: the tests and PyInstaller run at the same time, and two
# `uv run`s syncing one .venv at once would fight over it
uv sync -q --group build --group dev
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }

$tests = $null
if (-not $NoTest) {
    Step "tests: started alongside the build (log: build\tests.log)"
    New-Item -ItemType Directory -Force build | Out-Null
    $tests = Start-Process -FilePath uv -ArgumentList "run", "--no-sync", "pytest", "-n", "auto", "-q", "-p", "no:cacheprovider" `
        -RedirectStandardOutput build\tests.log -RedirectStandardError build\tests.err.log -NoNewWindow -PassThru
    $null = $tests.Handle  # PowerShell 5.1 only reports ExitCode for a process whose handle was taken early
}

Step ("PyInstaller: the program and the app, one analysis" + $(if ($Clean) { " (clean)" } else { "" }))
if ($Clean -and (Test-Path build\win)) { Remove-Item -Recurse -Force build\win }
foreach ($d in "dist-win\FloorplanCAD", "dist-win\FloorplanCAD.exe", "dist-win-app") { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
$env:FLOORPLAN_WIN_APP = "1"
# PyInstaller logs to stderr; under $ErrorActionPreference=Stop PowerShell 5.1 would treat that as a failure
$ErrorActionPreference = "Continue"
uv run --no-sync pyinstaller packaging\floorplan-cad.spec --noconfirm --distpath dist-win --workpath build\win --log-level ERROR 2>&1 |
    Where-Object { "$_" -notmatch 'networkx' } | ForEach-Object { "$_" }
$code = $LASTEXITCODE
$ErrorActionPreference = "Stop"
Remove-Item Env:FLOORPLAN_WIN_APP
if ($code -ne 0 -or -not (Test-Path dist-win\FloorplanCAD.exe) -or -not (Test-Path "dist-win\FloorplanCAD\Floorplan CAD.exe")) {
    throw "PyInstaller failed (exit $code)"
}

Step "smoke test (log: build\smoke\smoke.log)"
if (Test-Path build\smoke) { Remove-Item -Recurse -Force build\smoke }
New-Item -ItemType Directory -Force build\smoke | Out-Null
$smokeLog = "build\smoke\smoke.log"
# the programs write notes to stderr (matplotlib's first-run font cache, ezdxf); PowerShell 5.1 would show each as
# a red error, so they go to the log, and the exit codes decide
$ErrorActionPreference = "Continue"
function Smoke($name, [scriptblock]$run) {
    "`n==== $name" | Out-File -Append -Encoding utf8 $smokeLog
    & $run 2>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $smokeLog
    if ($LASTEXITCODE -ne 0) {
        Get-Content $smokeLog -Tail 25 | ForEach-Object { Write-Host "  $_" }
        throw "smoke test failed: $name"
    }
    Write-Host "  ok  $name"
}
# the single-file program unpacks itself on every start (seconds each), so it only shows it starts; the exports run
# on the app's floorplan-cad.exe, built from the same analysis, so they test the same modules
$cli = ".\dist-win\FloorplanCAD\floorplan-cad.exe"
Smoke "FloorplanCAD.exe starts" { .\dist-win\FloorplanCAD.exe version }
Smoke "2D export: DXF and picture" { & $cli export examples\two-bed-flat.json -o build\smoke\flat.dxf --png build\smoke\flat.png }
Smoke "3D export: HTML, GLB, IFC, 3D DXF, picture" {
    & $cli export3d examples\two-storey-house.json --html build\smoke\house.html --glb build\smoke\house.glb `
        --ifc build\smoke\house.ifc --dxf build\smoke\house-3d.dxf --png build\smoke\house.png }
Smoke "DXF import" { & $cli import examples\two-storey-house.dxf -o build\smoke\imported.json }
# and a whole MCP session, as Claude runs it: the extension in the installed app starts this same program
$env:FLOORPLAN_EXE = $cli; $env:FLOORPLAN_SMOKE_WORKDIR = "$PWD\build\smoke\mcp"
Smoke "MCP session, as Claude runs it" { uv run --no-sync python scripts\smoke_mcp.py }
# and the Studio, as the app shows it: its pages draw plans as SVG, a module no command-line export needs
Smoke "Studio: plan drawing (SVG), picture, live 3D" { uv run --no-sync python scripts\smoke_studio.py }
Remove-Item Env:FLOORPLAN_EXE, Env:FLOORPLAN_SMOKE_WORKDIR
$ErrorActionPreference = "Stop"

Step "Claude extension"
uv run --no-sync python scripts\pack_mcpb.py dist-win\FloorplanCAD.exe | Select-Object -Last 1

Step "app: add the extension template"
New-Item -ItemType Directory dist-win-app | Out-Null
Move-Item dist-win\FloorplanCAD dist-win-app\FloorplanCAD
New-Item -ItemType Directory -Force dist-win-app\FloorplanCAD\_internal\extension | Out-Null
# only the manifest and icon: the app builds the .mcpb from its own files (floorplan/claude_ext.py)
uv run --no-sync python scripts\pack_mcpb.py --template dist-win-app\FloorplanCAD\_internal\extension | Select-Object -Last 1
Copy-Item packaging\app-mode.txt dist-win-app\FloorplanCAD\_internal\
Copy-Item LICENSE, NOTICE, THIRD-PARTY-NOTICES.txt dist-win-app\FloorplanCAD\  # next to the app, where people look

if ($nsis) {
    Step ("installer" + $(if ($Fast) { " (fast compression)" } else { "" }))
    $nsisArgs = @("-V2", "-DVERSION=$V", "-DSRC=$PWD\dist-win-app\FloorplanCAD", "-DOUT=$PWD\dist-win-app\FloorplanCAD-$V-Setup.exe")
    if ($Fast) { $nsisArgs += "-DFAST=1" }
    & $nsis @nsisArgs packaging\windows-installer.nsi
    if ($LASTEXITCODE -ne 0) { throw "makensis failed" }
} else {
    Write-Host "NSIS is not installed, so no installer (winget install NSIS.NSIS). The app is in dist-win-app\FloorplanCAD."
}

$failed = $false
if ($tests) {
    Step "waiting for the tests"
    $tests.WaitForExit()
    Get-Content build\tests.log -Tail 3 | ForEach-Object { Write-Host "  $_" }
    if ($tests.ExitCode -ne 0) { $failed = $true; Write-Host "THE TESTS FAILED: see build\tests.log" -ForegroundColor Red }
}

Get-ChildItem dist-win-app\*.exe, dist-win\*.exe, dist-win\*.mcpb -ErrorAction SilentlyContinue |
    Select-Object Name, @{ n = "MB"; e = { [math]::Round($_.Length / 1MB, 1) } } | Format-Table | Out-String | Write-Host
Step $(if ($failed) { "built, but the tests failed" } else { "done" })
if ($failed) { exit 1 }
