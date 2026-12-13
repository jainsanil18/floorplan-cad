"""Copy Microsoft's 64-bit C++ runtime DLLs out of the unpacked VC++ redistributable into C:\\vcredist,
so PyInstaller can ship them next to the program (app-local deployment, which Microsoft allows).
On a real Windows build machine PyInstaller takes them from System32 instead."""

import pathlib
import shutil

import pefile

WANT = ("msvcp140", "vcruntime140", "concrt140")
src, out = pathlib.Path(r"Z:\tmp\vc\x"), pathlib.Path(r"C:\vcredist")
out.mkdir(exist_ok=True)
best = {}
for f in src.rglob("*"):  # inside the redistributable they are named like msvcp140.dll_amd64
    name = f.name.lower()
    if not f.is_file() or not name.startswith(WANT) or ".dll" not in name:
        continue
    pe = pefile.PE(str(f), fast_load=True)
    if pe.FILE_HEADER.Machine != 0x8664:  # x64 only
        continue
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
    info = pe.VS_FIXEDFILEINFO[0] if getattr(pe, "VS_FIXEDFILEINFO", None) else None
    ver = (info.FileVersionMS, info.FileVersionLS) if info else (0, 0)
    key = name[: name.index(".dll") + 4]
    if key not in best or ver > best[key][0]:
        best[key] = (ver, f)
for key, (ver, f) in sorted(best.items()):
    shutil.copy2(f, out / key)
    print(f"{key}  {ver[0] >> 16}.{ver[0] & 0xFFFF}.{ver[1] >> 16}.{ver[1] & 0xFFFF}")
assert "msvcp140.dll" in best, "no x64 msvcp140.dll in the redistributable"
