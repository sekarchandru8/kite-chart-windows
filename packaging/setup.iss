; Inno Setup recipe for Kite-Chart-Setup.exe (run by build.ps1).
; Installs for the current Windows user, without administrator rights. The app
; brings its own Python and libraries; only Microsoft Edge WebView2, which draws
; the window, can be missing (on some Windows 10 PCs): it is then downloaded
; from Microsoft and installed.
;
; Defines from build.ps1: AppDir (the built app), OutDir, AppVer.

[Setup]
AppId={{7C1E0B0E-5D0B-4B63-9C0F-3B0C6A2F9D41}
AppName=Kite Chart
AppVersion={#AppVer}
AppVerName=Kite Chart {#AppVer}
AppPublisher=chandru
AppPublisherURL=https://github.com/sekarchandru8/kite-chart-windows
VersionInfoVersion={#AppVer}
DefaultDirName={localappdata}\Programs\Kite Chart
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
; The name winapp.only_copy() holds while the app runs: setup asks to close it first.
AppMutex=KiteChart-running
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\Kite Chart.exe
OutputDir={#OutDir}
OutputBaseFilename=Kite-Chart-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: desktopicon; Description: "Put a shortcut on the Desktop"

[InstallDelete]
; An update must not leave files of the old version behind.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\Kite Chart"; Filename: "{app}\Kite Chart.exe"
Name: "{userdesktop}\Kite Chart"; Filename: "{app}\Kite Chart.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Kite Chart.exe"; Description: "Open Kite Chart"; Flags: postinstall nowait skipifsilent

[Code]
const
  WebView2Key = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2Url = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';

var
  DownloadPage: TDownloadWizardPage;

function HasVersion(Root: Integer; Key: String): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(Root, Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0');
end;

{ The same three places the app looks in (winapp.webview2_version). }
function WebView2Installed: Boolean;
begin
  Result := HasVersion(HKLM, 'SOFTWARE\WOW6432Node\' + WebView2Key)
         or HasVersion(HKLM, 'SOFTWARE\' + WebView2Key)
         or HasVersion(HKCU, 'Software\' + WebView2Key);
end;

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage('Getting Microsoft Edge WebView2',
    'Kite Chart needs it to draw its window. It comes from Microsoft.', nil);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Result := '';
#ifndef TestDownload
  if WebView2Installed then
    Exit;
#endif
  DownloadPage.Clear;
  DownloadPage.Add(WebView2Url, 'MicrosoftEdgeWebview2Setup.exe', '');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      Result := 'Microsoft Edge WebView2 could not be downloaded. Check the internet connection and try again.'
        + #13#10#13#10 + GetExceptionMessage;
      Exit;
    end;
#ifdef TestDownload
    { For testing the download on a PC that has WebView2: keep the file, install nothing. }
    FileCopy(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), ExpandConstant('{param:KEEP}'), False);
    Result := 'Download test finished.';
    Exit;
#endif
    DownloadPage.SetText('Installing Microsoft Edge WebView2...', '');
    Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '', SW_SHOW, ewWaitUntilTerminated, Code);
    if not WebView2Installed then
      Result := 'Microsoft Edge WebView2 could not be installed (code ' + IntToStr(Code) + '). Restart the PC and try again.';
  finally
    DownloadPage.Hide;
  end;
end;
