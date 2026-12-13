# Build FloorplanCAD.exe and the Claude Desktop extension on a Windows PC.
# Run in PowerShell from the project folder:   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
$ErrorActionPreference = "Stop"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (Python package manager) from astral.sh ..."
    powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
uv sync --group build
uv run --group build pyinstaller packaging\floorplan-cad.spec --noconfirm --distpath dist --workpath build
Write-Host "Smoke test ..."
.\dist\FloorplanCAD.exe version
.\dist\FloorplanCAD.exe export3d examples\two-storey-house.json --html build\smoke.html --ifc build\smoke.ifc
.\dist\FloorplanCAD.exe import examples\two-storey-house.dxf -o build\smoke.json
uv run python scripts\pack_mcpb.py dist\FloorplanCAD.exe
Write-Host ""
Write-Host "Done:"
Write-Host "  dist\FloorplanCAD.exe        double-click it, choose 1 to add it to Claude Desktop"
Write-Host "  dist\FloorplanCAD-*.mcpb     or double-click this to install it as a Claude Desktop extension"
