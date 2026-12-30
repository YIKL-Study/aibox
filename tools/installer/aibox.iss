; Build with python -m tools.build_installer. All payload files come from the clean release ZIP.
[Setup]
AppId={{535A2975-40EE-42D3-B5BC-979A1B84CFAC}
AppName=aibox
AppVersion={#AppVersion}
AppVerName=aibox {#AppVersion}
AppPublisher=YYYLLL嵌入式
VersionInfoVersion={#AppVersion}.0
VersionInfoDescription=aibox 嵌入式工具箱离线安装程序
DefaultDirName={localappdata}\Programs\aibox
DefaultGroupName=aibox
DisableProgramGroupPage=yes
DisableDirPage=no
DisableWelcomePage=no
AllowNoIcons=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
OutputDir={#Output}
OutputBaseFilename=aibox-Setup-{#AppVersion}-Windows-x64
SetupIconFile=..\..\aibox\ui\app.ico
UninstallDisplayIcon={app}\aibox.exe
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
ChangesEnvironment=yes
CloseApplications=no
RestartApplications=no
CreateUninstallRegKey=not TestMode
SetupLogging=no

[Tasks]
Name: "desktop"; Description: "创建桌面快捷方式"
Name: "path"; Description: "将 aibox-cli 添加到当前用户的 PATH，重新打开终端后生效"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\aibox"; Filename: "{app}\aibox.exe"; WorkingDir: "{app}"
Name: "{group}\AI 使用指南"; Filename: "{app}\docs\AI使用指南.md"
Name: "{group}\卸载 aibox"; Filename: "{uninstallexe}"
Name: "{autodesktop}\aibox"; Filename: "{app}\aibox.exe"; WorkingDir: "{app}"; Tasks: desktop; Check: not TestMode

[Run]
Filename: "{app}\aibox.exe"; Description: "打开 aibox"; Flags: postinstall nowait skipifsilent; WorkingDir: "{app}"

[Messages]
SetupAppTitle=安装
SetupWindowTitle=安装 %1
UninstallAppTitle=卸载
UninstallAppFullTitle=卸载 %1
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=安装(&I)
ButtonOK=确定
ButtonCancel=取消
ButtonYes=是(&Y)
ButtonNo=否(&N)
ButtonFinish=完成(&F)
ButtonBrowse=浏览(&B)...
ButtonWizardBrowse=浏览(&R)...
ButtonNewFolder=新建文件夹(&M)
WelcomeLabel1=欢迎安装 aibox
WelcomeLabel2=本向导将为当前用户安装 [name/ver]，包含桌面工具箱、命令行程序、AI Skill、示例与运行库。%n%n安装过程无需联网。请先保存工作，退出已运行的 aibox 窗口和 CLI 会话。%n%n硬件驱动、编译器和外部调试器按需单独安装。
ClickNext=点击“下一步”继续，或点击“取消”退出。
ExitSetupTitle=退出安装
ExitSetupMessage=安装尚未完成，确定要退出吗？
BrowseDialogTitle=选择文件夹
BrowseDialogLabel=请选择目标文件夹，然后点击“确定”。
DirExistsTitle=文件夹已存在
DirExists=文件夹 %1 已存在，是否安装到此处？
DirDoesntExistTitle=创建文件夹
DirDoesntExist=文件夹 %1 不存在，是否创建？
WizardSelectDir=选择安装位置
SelectDirDesc=将 [name] 安装到哪个文件夹？
SelectDirLabel3=安装程序会把 [name] 的程序文件放在以下位置。
SelectDirBrowseLabel=点击“下一步”继续，也可以点击“浏览”选择其他文件夹。
DiskSpaceGBLabel=至少需要 [gb] GB 可用磁盘空间。
DiskSpaceMBLabel=至少需要 [mb] MB 可用磁盘空间。
WizardSelectTasks=选择附加任务
SelectTasksDesc=请选择安装选项
SelectTasksLabel2=选择安装 [name] 时需要执行的附加任务，然后点击“下一步”。
WizardReady=准备安装
ReadyLabel1=已准备好将 [name] 安装到你的电脑。
ReadyLabel2a=点击“安装”开始，或点击“上一步”更改选项。
ReadyLabel2b=点击“安装”开始。
ReadyMemoDir=安装位置
ReadyMemoGroup=开始菜单
ReadyMemoTasks=附加任务
WizardPreparing=正在准备安装
WizardInstalling=正在安装
InstallingLabel=正在安装 [name]，请稍候。
StatusCreateDirs=正在创建文件夹…
StatusExtractFiles=正在解压程序文件…
StatusCreateIcons=正在创建快捷方式…
StatusCreateRegistryEntries=正在登记应用…
StatusSavingUninstall=正在保存卸载信息…
StatusRunProgram=正在完成安装…
StatusRollback=正在撤销更改…
FinishedHeadingLabel=aibox 安装完成
FinishedLabelNoIcons=已安装 [name]。可从安装目录启动 aibox.exe。
FinishedLabel=已安装 [name]。可以使用快捷方式打开工具箱，或通过 aibox-cli.exe 调用命令行工具。
ClickFinish=点击“完成”退出安装向导。
ConfirmUninstall=确定要卸载 %1 吗？用户配置、日志和工程文件将保留。
UninstalledAll=已卸载 %1。
WizardUninstalling=正在卸载
UninstallStatusLabel=正在卸载 %1，请稍候。
StatusUninstalling=正在卸载 %1…

[Code]
const
  OwnerKey = 'Software\YYYLLL\aibox';

function TestMode: Boolean;
begin
  Result := ExpandConstant('{param:AIBOXTEST|0}') = '1';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if FileExists(ExpandConstant('{app}\aibox.exe')) and
     not FileExists(ExpandConstant('{app}\installed.flag')) then
    Result := '此处已有便携版，请选择单独的安装目录，以保留便携版配置。';
  if WizardIsTaskSelected('path') and (Pos(';', ExpandConstant('{app}')) > 0) then
    Result := '加入 PATH 时，安装目录不能包含分号。';
end;

procedure RemoveOwnedPath;
var
  Value, Owned: String;
  P: Integer;
begin
  if not RegQueryStringValue(HKCU, OwnerKey, 'PathAdded', Owned) then Exit;
  if CompareText(Owned, ExpandConstant('{app}')) <> 0 then Exit;
  if RegQueryStringValue(HKCU, 'Environment', 'Path', Value) then begin
    Value := ';' + Value + ';';
    P := Pos(';' + Uppercase(Owned) + ';', Uppercase(Value));
    if P > 0 then begin
      Delete(Value, P, Length(Owned) + 1);
      Value := Copy(Value, 2, Length(Value) - 2);
      RegWriteExpandStringValue(HKCU, 'Environment', 'Path', Value);
    end;
  end;
  RegDeleteValue(HKCU, OwnerKey, 'PathAdded');
  RegDeleteKeyIfEmpty(HKCU, OwnerKey);
end;

function UpdateDiscovery(Action: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := Exec(ExpandConstant('{app}\aibox-cli.exe'),
    '--aibox-install-record ' + Action, ExpandConstant('{app}'),
    SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Value, Folder: String;
begin
  if CurStep <> ssPostInstall then Exit;
  if not UpdateDiscovery('register') then
    RaiseException('无法写入 aibox 的程序位置登记，请检查用户配置目录权限。');
  if TestMode then Exit;
  if not WizardIsTaskSelected('path') then begin
    RemoveOwnedPath;
    Exit;
  end;
  Folder := ExpandConstant('{app}');
  Value := '';
  if RegValueExists(HKCU, 'Environment', 'Path') and
     not RegQueryStringValue(HKCU, 'Environment', 'Path', Value) then Exit;
  if Pos(';' + Uppercase(Folder) + ';', ';' + Uppercase(Value) + ';') > 0 then Exit;
  if (Value <> '') and (Copy(Value, Length(Value), 1) <> ';') then Value := Value + ';';
  if RegWriteExpandStringValue(HKCU, 'Environment', 'Path', Value + Folder) then
    RegWriteStringValue(HKCU, OwnerKey, 'PathAdded', Folder);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then begin
    if not UpdateDiscovery('remove') then
      Log('未能更新 aibox 的程序位置登记。');
    RemoveOwnedPath;
  end;
end;
