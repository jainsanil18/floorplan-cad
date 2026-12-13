# Builds the Windows program on a Mac or Linux machine: Windows Python + PyInstaller running under Wine,
# inside an x86-64 Debian container. Everything comes from official sources: WineHQ's Debian packages,
# python.org's Windows Python (its NuGet package: a plain zip, no installer to drive), and PyPI wheels.
#   scripts/build_windows_docker.sh
#
# proxy-tools only comes as source (pure Python), so pip builds that one; every other package is a wheel.
# WineHQ 12 rather than Debian's Wine 10: IfcOpenShell's native code calls C-runtime functions (crealf and the
# other complex-number helpers) that Wine 10's ucrtbase does not implement, and Python 3.12 calls
# propsys.VariantToString, which Wine 8 lacks. Real Windows has all of them; only the build needs a new Wine.
FROM --platform=linux/amd64 debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=" WINEPREFIX=/wine
ARG WINE_VERSION=12.0~rc2~trixie-1
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg unzip cabextract \
    && mkdir -pm755 /etc/apt/keyrings \
    && curl -fsSL https://dl.winehq.org/wine-builds/winehq.key | gpg --dearmor -o /etc/apt/keyrings/winehq-archive.key \
    && curl -fsSL -o /etc/apt/sources.list.d/winehq-trixie.sources https://dl.winehq.org/wine-builds/debian/dists/trixie/winehq-trixie.sources \
    && dpkg --add-architecture i386 && apt-get update \
    && apt-get install -y --install-recommends winehq-devel=${WINE_VERSION} wine-devel=${WINE_VERSION} \
       wine-devel-amd64=${WINE_VERSION} wine-devel-i386=${WINE_VERSION} \
    && rm -rf /var/lib/apt/lists/*
ARG PYVER=3.12.10
RUN curl -fsSL -o /tmp/py.zip "https://www.nuget.org/api/v2/package/python/${PYVER}" \
    && mkdir -p /wine/drive_c/Python && unzip -q /tmp/py.zip "tools/*" -d /tmp/py && cp -r /tmp/py/tools/. /wine/drive_c/Python/ \
    && rm -rf /tmp/py /tmp/py.zip \
    && (wineboot --init >/dev/null 2>&1; wineserver -w) \
    && wine 'C:\Python\python.exe' -m ensurepip --upgrade && wineserver -w
COPY requirements-win.txt /tmp/req.txt
RUN wine 'C:\Python\python.exe' -m pip install --no-warn-script-location --only-binary=:all: --no-binary=proxy-tools -r /tmp/req.txt && wineserver -w \
    && wine 'C:\Python\python.exe' -c "import ifcopenshell, ifcopenshell.geom, ezdxf, shapely, trimesh, matplotlib, mcp, webview; print('imports ok')" \
    && wineserver -w
# Microsoft's C++ runtime (msvcp140.dll and friends) from the official VC++ 2015-2022 redistributable, shipped
# inside the program: IfcOpenShell needs it and Wine only has look-alikes, which PyInstaller rightly leaves out.
COPY pick_vcredist.py /tmp/pick_vcredist.py
RUN curl -fsSL -o /tmp/vc.exe https://aka.ms/vs/17/release/vc_redist.x64.exe \
    && mkdir -p /tmp/vc/x && cabextract -q -d /tmp/vc /tmp/vc.exe \
    && for c in /tmp/vc/a*; do mkdir -p "/tmp/vc/x/${c##*/}"; cabextract -q -d "/tmp/vc/x/${c##*/}" "$c" 2>/dev/null || true; done \
    && wine 'C:\Python\python.exe' 'Z:\tmp\pick_vcredist.py' && wineserver -w && rm -rf /tmp/vc /tmp/vc.exe
ENV FLOORPLAN_VCREDIST='C:\vcredist'
WORKDIR /src
# NSIS (the Linux makensis) builds the Windows app's installer, FloorplanCAD-<version>-Setup.exe
RUN apt-get update && apt-get install -y --no-install-recommends nsis && rm -rf /var/lib/apt/lists/*
