; LeRTX Windows installer (NSIS).
;
; Same install layout and behaviour as LeRTX.iss, but buildable on Linux CI
; with `makensis` so release artifacts can be produced without a Windows
; host. desktop/packaging/build_release.py stages the application tree and
; invokes:
;   makensis -DAppVersion=<v> -DStageDir=<staged tree> -DOutFile=<exe> LeRTX.nsi
; The installer copies the source per-user, then runs bootstrap.ps1, which
; ensures a real Python 3.11/3.12 and delegates to `desktop/manage.py setup`.

Unicode true
!ifndef AppVersion
  !define AppVersion "0.0.0"
!endif
!ifndef StageDir
  !error "StageDir must point at the staged LeRTX application tree"
!endif
!ifndef OutFile
  !define OutFile "LeRTX-Setup-${AppVersion}.exe"
!endif

!include "MUI2.nsh"

Name "LeRTX ${AppVersion}"
OutFile "${OutFile}"
InstallDir "$LOCALAPPDATA\Programs\LeRTX"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
VIProductVersion "${AppVersion}.0"
VIAddVersionKey "ProductName" "LeRTX"
VIAddVersionKey "ProductVersion" "${AppVersion}"
VIAddVersionKey "FileVersion" "${AppVersion}"
VIAddVersionKey "FileDescription" "LeRTX digital-twin workspace installer"
VIAddVersionKey "CompanyName" "LeRTX"
VIAddVersionKey "LegalCopyright" "LeRTX contributors"

!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\{FFB05A3D-C86C-404A-8C16-899C133C3634}"

!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "LeRTX" SecMain
  SetOutPath "$INSTDIR"
  File /r "${StageDir}\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "LeRTX"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${AppVersion}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "LeRTX"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1

  DetailPrint "Setting up LeRTX (downloads NVIDIA SDK components; this can take several minutes)..."
  nsExec::ExecToLog 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\desktop\packaging\windows\bootstrap.ps1" -InstallDir "$INSTDIR"'
  Pop $0
  StrCmp $0 "0" setup_ok
    MessageBox MB_ICONEXCLAMATION "LeRTX setup did not finish (exit $0). Re-run:$\r$\npython $\"$INSTDIR\desktop\manage.py$\" setup"
    Goto done
  setup_ok:
  CreateDirectory "$SMPROGRAMS\LeRTX"
  CreateShortcut "$SMPROGRAMS\LeRTX\LeRTX.lnk" "$INSTDIR\.venv\Scripts\pythonw.exe" '"$INSTDIR\desktop\manage.py" run' "$INSTDIR\.venv\Scripts\pythonw.exe"
  done:
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\LeRTX\LeRTX.lnk"
  RMDir "$SMPROGRAMS\LeRTX"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
  ; Runtime-created content (.venv, caches) is untracked; remove the whole
  ; per-user install directory. User documents live outside $INSTDIR.
  RMDir /r "$INSTDIR"
SectionEnd
