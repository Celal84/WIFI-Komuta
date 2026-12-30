; Ağ Kontrol Merkezi kurulumu (Inno Setup 6). Yönetici izni istemez; yalnızca geçerli kullanıcıya kurar.
; Derleme: iscc /DSurum=1.6.0 windows\kurulum.iss   (önce PyInstaller ile dist\AgKontrol üretilir)
#define Ad "Ağ Kontrol Merkezi"

[Setup]
AppId={{6E0B7C52-3D1B-4E57-9A53-5C1F6C6E2A16}
AppName={#Ad}
AppVersion={#Surum}
AppVerName={#Ad} {#Surum}
AppPublisher=Celal84
AppPublisherURL=https://github.com/Celal84/WIFI-Komuta
DefaultDirName={localappdata}\Programs\AgKontrolMerkezi
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
CloseApplications=force
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\build\simge.ico
UninstallDisplayIcon={app}\AgKontrol.exe
UninstallDisplayName={#Ad}
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
OutputDir=..\dist
OutputBaseFilename=Ag_Kontrol_Merkezi_Kurulum_v{#Surum}

[Languages]
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\AgKontrol\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#Ad}"; Filename: "{app}\AgKontrol.exe"; AppUserModelID: "Celal84.AgKontrolMerkezi"
Name: "{autodesktop}\{#Ad}"; Filename: "{app}\AgKontrol.exe"; AppUserModelID: "Celal84.AgKontrolMerkezi"

[Run]
Filename: "{app}\AgKontrol.exe"; Description: "{#Ad} programını aç"; Flags: nowait postinstall

[UninstallRun]
Filename: "{app}\AgKontrol.exe"; Parameters: "--kaldir"; RunOnceId: "Kaldir"; Flags: runhidden

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var Kod: Integer;
begin
  { Çalışan eski sürümü düzgün kapat; kayıtlar yarım kalmasın }
  if FileExists(ExpandConstant('{app}\AgKontrol.exe')) then
    Exec(ExpandConstant('{app}\AgKontrol.exe'), '--durdur', '', SW_HIDE, ewWaitUntilTerminated, Kod);
  Result := '';
end;
