"""Copy Microsoft's 64-bit C++ runtime DLLs out of the unpacked VC++ redistributable into C:\\vcredist,
so PyInstaller can ship them next to the program (app-local deployment, which Microsoft allows).
On a real Windows build machine PyInstaller takes them from System32 instead.

The x64 redistributable also carries ARM64X builds of some of these DLLs (for x64 programs on Windows on Arm).
They have the same name, the same version and an x64 machine type in their header, but they fail to initialize
on an ordinary x64 PC: a shipped ARM64X vcruntime140_1.dll made numpy's C extension fail to load ("A dynamic
link library (DLL) initialization routine failed") and the app would not open. Only plain x64 builds are taken:
an ARM64X/ARM64EC build is told apart by the CHPE metadata in its load config."""

import pathlib
import shutil

import pefile

WANT = ("msvcp140", "vcruntime140", "concrt140")
NEED = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")  # Python and numpy need these; fail the build without them
src, out = pathlib.Path(r"Z:\tmp\vc\x"), pathlib.Path(r"C:\vcredist")
out.mkdir(exist_ok=True)


def is_arm64x(pe: pefile.PE) -> bool:
    """ARM64X / ARM64EC images say x64 in their header; their load config points at CHPE metadata."""
    lc = getattr(pe, "DIRECTORY_ENTRY_LOAD_CONFIG", None)
    return bool(lc and getattr(lc.struct, "CHPEMetadataPointer", 0))


best = {}
for f in src.rglob("*"):  # inside the redistributable they are named like msvcp140.dll_amd64
    name = f.name.lower()
    if not f.is_file() or not name.startswith(WANT) or ".dll" not in name:
        continue
    pe = pefile.PE(str(f), fast_load=True)
    if pe.FILE_HEADER.Machine != 0x8664:  # x64 only
        continue
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"],
                                           pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_LOAD_CONFIG"]])
    if is_arm64x(pe):
        print(f"skip {f.relative_to(src)}  (ARM64X build, not plain x64)")
        continue
    info = pe.VS_FIXEDFILEINFO[0] if getattr(pe, "VS_FIXEDFILEINFO", None) else None
    ver = (info.FileVersionMS, info.FileVersionLS) if info else (0, 0)
    key = name[: name.index(".dll") + 4]
    if key not in best or ver > best[key][0]:
        best[key] = (ver, f)
for key, (ver, f) in sorted(best.items()):
    shutil.copy2(f, out / key)
    print(f"{key}  {ver[0] >> 16}.{ver[0] & 0xFFFF}.{ver[1] >> 16}.{ver[1] & 0xFFFF}  from {f.relative_to(src)}")
missing = [n for n in NEED if n not in best]
assert not missing, f"no plain x64 {', '.join(missing)} in the redistributable"
