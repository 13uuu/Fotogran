Target amd64-unicode
!include "MUI2.nsh"
!include "LogicLib.nsh"
!define APPKEY "Software\13uuu\Fotogran"
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Fotogran.PhotoConverter"
Name "Фотогрань"
Caption "Фотогрань ${VERSION} | Установка"
UninstallCaption "Фотогрань ${VERSION} | Удаление"
BrandingText "Фотогрань  ·  13uuu"
!ifdef UPDATE_ONLY
    !define PACKAGE "Update"
!else
    !define PACKAGE "Setup"
!endif
OutFile "Fotogran-${PACKAGE}-${VERSION}-x64.exe"
InstallDir "$LOCALAPPDATA\Programs\Fotogran"
InstallDirRegKey HKCU "${APPKEY}" "InstallDir"
RequestExecutionLevel user
SetCompressor lzma
VIProductVersion "${BASE_VERSION}.0"
VIAddVersionKey /LANG=1049 "CompanyName" "13uuu"
VIAddVersionKey /LANG=1049 "FileDescription" "Установщик Фотограни"
VIAddVersionKey /LANG=1049 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1049 "LegalCopyright" "© 13uuu"
VIAddVersionKey /LANG=1049 "ProductName" "Фотогрань"
VIAddVersionKey /LANG=1049 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=1049 "OriginalFilename" "Fotogran-${PACKAGE}-${VERSION}-x64.exe"

!define MUI_ICON "app.ico"
!define MUI_UNICON "app.ico"
!define MUI_BGCOLOR "141925"
!define MUI_TEXTCOLOR "F0F3F9"
!define MUI_INSTFILESPAGE_COLORS "F0F3F9 1E2534"
!define MUI_DIRECTORYPAGE_BGCOLOR "1E2534"
!define MUI_DIRECTORYPAGE_TEXTCOLOR "${MUI_TEXTCOLOR}"
!define MUI_CUSTOMFUNCTION_GUIINIT InitDarkWindow
!define MUI_CUSTOMFUNCTION_UNGUIINIT un.InitDarkWindow
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_RIGHT
!define MUI_HEADERIMAGE_BITMAP "modern-header.bmp"
!define MUI_WELCOMEFINISHPAGE_BITMAP "modern-wizard.bmp"
!ifdef UPDATE_ONLY
!define MUI_WELCOMEPAGE_TITLE "Обновление Фотограни"
!define MUI_WELCOMEPAGE_TEXT "Версия ${VERSION} для установленной Фотограни ${UPDATE_FROM}.$\r$\n$\r$\nЗакройте Фотогрань и нажмите «Установить». В программе появится восстановление повреждённых фото. Установленные модели Мии сохранятся."
!insertmacro MUI_PAGE_WELCOME
!else
!define MUI_WELCOMEPAGE_TITLE "Установка Фотограни"
!define MUI_WELCOMEPAGE_TEXT "Версия ${VERSION} от 13uuu.$\r$\n$\r$\nФотогрань конвертирует фотографии в HEIC, JPEG, PNG, WebP, BMP и PDF.$\r$\n$\r$\nЗакройте Фотогрань и нажмите «Далее», чтобы начать установку."
!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_HEADER_SUBTEXT "Выберите папку для установки Фотограни."
!define MUI_DIRECTORYPAGE_TEXT_TOP "Чтобы установить программу в указанную папку, нажмите «Установить». Чтобы выбрать другую папку, нажмите «Обзор»."
!define MUI_PAGE_CUSTOMFUNCTION_SHOW DarkDirectory
!insertmacro MUI_PAGE_DIRECTORY
!endif
!define MUI_PAGE_HEADER_SUBTEXT "Дождитесь завершения установки."
!define MUI_PAGE_CUSTOMFUNCTION_SHOW DarkProgress
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "Фотогрань установлена"
!define MUI_FINISHPAGE_TEXT "Версия ${VERSION} готова к работе. Приложение доступно в меню «Пуск»."
!define MUI_FINISHPAGE_RUN "$INSTDIR\Fotogran.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Запустить Фотогрань"
!define MUI_PAGE_CUSTOMFUNCTION_SHOW DarkFinish
!insertmacro MUI_PAGE_FINISH
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.DarkConfirm
!insertmacro MUI_UNPAGE_CONFIRM
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.DarkProgress
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Russian"

!macro DarkTheme PREFIX
Function ${PREFIX}InitDarkWindow
    SetCtlColors $HWNDPARENT "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
    SetCtlColors $mui.Branding.Background "" "${MUI_BGCOLOR}"
    SetCtlColors $mui.Branding.Text "AEBBD0" "${MUI_BGCOLOR}"
    ; Тёмная рамка на поддерживаемых версиях Windows 10 и 11.
    System::Call 'dwmapi::DwmSetWindowAttribute(p $HWNDPARENT, i 20, *i 1, i 4) i.r0'
    ${If} $0 != 0
        System::Call 'dwmapi::DwmSetWindowAttribute(p $HWNDPARENT, i 19, *i 1, i 4)'
    ${EndIf}
FunctionEnd

Function ${PREFIX}DarkProgress
    SetCtlColors $mui.InstFilesPage "" "${MUI_BGCOLOR}"
    SetCtlColors $mui.InstFilesPage.Text "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
FunctionEnd
!macroend
!insertmacro DarkTheme ""
!insertmacro DarkTheme "un."

!ifndef UPDATE_ONLY
Function DarkDirectory
    SetCtlColors $mui.DirectoryPage "" "${MUI_BGCOLOR}"
    SetCtlColors $mui.DirectoryPage.Text "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
    System::Call 'uxtheme::SetWindowTheme(p $mui.DirectoryPage.DirectoryBox, w " ", w " ")'
    SetCtlColors $mui.DirectoryPage.DirectoryBox "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
    SetCtlColors $mui.DirectoryPage.SpaceRequired "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
    SetCtlColors $mui.DirectoryPage.SpaceAvailable "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
FunctionEnd

!endif

Function DarkFinish
    ; Иначе системная тема может нарисовать подпись флажка чёрным.
    System::Call 'uxtheme::SetWindowTheme(p $mui.FinishPage.Run, w " ", w " ")'
    SetCtlColors $mui.FinishPage.Run "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
FunctionEnd

Function un.DarkConfirm
    SetCtlColors $mui.UnConfirmPage "" "${MUI_BGCOLOR}"
    SetCtlColors $mui.UnConfirmPage.Text "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
    SetCtlColors $mui.UnConfirmPage.DirectoryText "${MUI_TEXTCOLOR}" "${MUI_BGCOLOR}"
    SetCtlColors $mui.UnConfirmPage.Directory "${MUI_TEXTCOLOR}" "1E2534"
FunctionEnd

!macro CheckRunning
    System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Fotogran.PhotoConverter.Running") p.r0'
    ${If} $0 P<> 0
        System::Call 'kernel32::CloseHandle(p r0)'
        MessageBox MB_OK|MB_ICONEXCLAMATION "Закройте Фотогрань и повторите попытку." /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
!macroend

Section "Фотогрань"
    !insertmacro CheckRunning
    !ifdef UPDATE_ONLY
    ReadRegStr $0 HKCU "${APPKEY}" "Version"
    ReadRegStr $1 HKCU "${APPKEY}" "InstallDir"
    ; 2.2.8 — предыдущая тестовая сборка с модулем восстановления.
    ${If} $0 == "2.2.8"
    ${AndIf} ${FileExists} "$INSTDIR\runtime\photo_recovery.py"
        StrCpy $0 "${UPDATE_FROM}"
    ${EndIf}
    ${If} $0 == "${VERSION}"
    ${OrIf} $0 == "${UPDATE_FROM}Beta"
        StrCpy $0 "${UPDATE_FROM}"
    ${EndIf}
    ${If} $0 != "${UPDATE_FROM}"
    ${OrIf} $1 != "$INSTDIR"
    ${OrIfNot} ${FileExists} "$INSTDIR\Fotogran.exe"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\photo_converter.py"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\python313.dll"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\portrait.dll"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\onnxruntime.dll"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\assets\gfpgan.onnx"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\assets\general.onnx"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\assets\yunet.onnx"
        MessageBox MB_OK|MB_ICONEXCLAMATION "Не найдена совместимая установка. Сначала установите полную версию ${UPDATE_FROM}." /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    SetOutPath "$INSTDIR\runtime\assets"
    File "app\runtime\assets\doctor.webp"
    SetOutPath "$INSTDIR\runtime"
    File "app\runtime\photo_recovery.py"
    File "app\runtime\fotogran_updates.py"
    File "app\runtime\photo_converter.py"
    SetOutPath "$INSTDIR"
    File "app\Fotogran.exe"
    !else
    SetOutPath "$INSTDIR"
    File /r /x "*.onnx" "app\*"
    SetOutPath "$INSTDIR\runtime\assets"
    SetCompress off
    File "app\runtime\assets\*.onnx"
    SetCompress auto
    SetOutPath "$INSTDIR"
    !endif
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateShortcut "$SMPROGRAMS\Фотогрань.lnk" "$INSTDIR\Fotogran.exe"
    WriteRegStr HKCU "${APPKEY}" "InstallDir" "$INSTDIR"
    WriteRegStr HKCU "${APPKEY}" "Version" "${VERSION}"
    !if "${VERSION}" == "2.2.7"
        WriteRegStr HKCU "${APPKEY}" "MiaWelcome" "${VERSION}"
    !endif
    WriteRegStr HKCU "${UNKEY}" "DisplayName" "Фотогрань"
    WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${UNKEY}" "Publisher" "13uuu"
    WriteRegStr HKCU "${UNKEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNKEY}" "DisplayIcon" "$INSTDIR\Fotogran.exe,0"
    WriteRegStr HKCU "${UNKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${UNKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${UNKEY}" "EstimatedSize" ${SIZE_KB}
    WriteRegDWORD HKCU "${UNKEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNKEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
    !insertmacro CheckRunning
    ReadRegStr $0 HKCU "${APPKEY}" "InstallDir"
    ${If} $0 == "$INSTDIR"
        Delete "$SMPROGRAMS\Фотогрань.lnk"
        DeleteRegKey HKCU "${UNKEY}"
        DeleteRegKey HKCU "${APPKEY}"
    ${EndIf}
    !include "remove.nsh"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
SectionEnd
