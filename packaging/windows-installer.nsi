; Windows installer for the Floorplan CAD app: FloorplanCAD-<version>-Setup.exe.
; Installs for the current user only (no admin rights): into %LOCALAPPDATA%\Programs\Floorplan CAD, with a Start
; menu entry, a desktop shortcut and an entry in Settings > Apps to uninstall it. Built on Linux with makensis:
;   makensis -DVERSION=0.3.1 -DSRC=dist-win-app/FloorplanCAD -DOUT=dist-win-app/FloorplanCAD-0.3.1-Setup.exe packaging/windows-installer.nsi
Unicode true
!include "MUI2.nsh"

!ifndef VERSION
  !error "pass -DVERSION=x.y.z"
!endif
Name "Floorplan CAD"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\Floorplan CAD"
InstallDirRegKey HKCU "Software\Floorplan CAD" "InstallDir"
RequestExecutionLevel user
!ifdef FAST  ; -DFAST=1: quick test builds, a bigger file
  SetCompressor zlib
!else
  SetCompressor /SOLID lzma
  SetCompressorDictSize 64  ; MB: a big window finds the program code the two .exe files share
!endif
BrandingText "Floorplan CAD ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "Floorplan CAD"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "Floorplan CAD installer"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "Copyright 2026 Sanil Jain. Apache License 2.0"

!define MUI_ICON "icon.ico"
!define MUI_UNICON "icon.ico"
!define MUI_FINISHPAGE_RUN "$INSTDIR\Floorplan CAD.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Open Floorplan CAD"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

!define UNINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\FloorplanCAD"

Section "Floorplan CAD"
  ; an update replaces the old program files; plans and settings live in the plans folder, not here
  RMDir /r "$INSTDIR\_internal"
  SetOutPath "$INSTDIR"
  File /r "${SRC}\*"  ; a backslash: Windows makensis finds no files after "/*"; Linux makensis converts it
  WriteUninstaller "$INSTDIR\Uninstall Floorplan CAD.exe"
  CreateShortcut "$SMPROGRAMS\Floorplan CAD.lnk" "$INSTDIR\Floorplan CAD.exe"
  CreateShortcut "$DESKTOP\Floorplan CAD.lnk" "$INSTDIR\Floorplan CAD.exe"
  WriteRegStr HKCU "Software\Floorplan CAD" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST}" "DisplayName" "Floorplan CAD"
  WriteRegStr HKCU "${UNINST}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST}" "Publisher" "Floorplan CAD"
  WriteRegStr HKCU "${UNINST}" "DisplayIcon" "$INSTDIR\Floorplan CAD.exe"
  WriteRegStr HKCU "${UNINST}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST}" "UninstallString" '"$INSTDIR\Uninstall Floorplan CAD.exe"'
  WriteRegDWORD HKCU "${UNINST}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\Floorplan CAD.lnk"
  Delete "$DESKTOP\Floorplan CAD.lnk"
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\Floorplan CAD.exe"
  Delete "$INSTDIR\Uninstall Floorplan CAD.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINST}"
  DeleteRegKey HKCU "Software\Floorplan CAD"
SectionEnd
