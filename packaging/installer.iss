; ============================================================================
; 视频信息提取台（AIVideoStudio）Windows 安装器模板
; Inno Setup 6.x：在 packaging\ 目录执行 iscc installer.iss
;
; 安装策略：
;   - 每用户安装，PrivilegesRequired=lowest，无需管理员权限；
;   - 默认安装到 {localappdata}\Programs\AIVideoStudio；
;   - 用户数据固定保存在 {localappdata}\AIVideoStudio，卸载时询问是否保留；
;   - EULA、隐私政策与第三方许可是安装向导中的独立展示页/文件。
; ============================================================================

#define MyAppName "视频信息提取台"
#define MyAppVersion "2.0.6"
#define MyAppPublisher "void-HaoNan"
#define MyAppExeName "AIVideoStudio.exe"
#define MyAppId "{{8F6B0C7A-6D2E-4B7A-9C3F-2A1D5E7B9C40}"
#define DistDir "..\dist\AIVideoStudio"
#ifndef CompressionMode
  #define CompressionMode "lzma2/max"
#endif

; 发布时必须是已生成的真实 SOURCE_OFFER.md；编译验证可用 /DSourceOfferFile=...
; 指向临时文件，但默认值缺失仍会编译失败。
#ifndef SourceOfferFile
  #define SourceOfferFile "SOURCE_OFFER.md"
#endif

; 合规材料必须真实存在：缺失时直接编译失败，不能产出没有 GPL/LGPL 全文的
; 安装包。collect_notices.py 会同时生成 MANIFEST.json 与 licenses\。
#ifnexist "..\THIRD_PARTY_BUNDLE\MANIFEST.json"
  #error "THIRD_PARTY_BUNDLE/MANIFEST.json 缺失：先运行 python packaging/collect_notices.py"
#endif

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
VersionInfoVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\AIVideoStudio
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; 每用户安装：不请求管理员权限；如用户主动选择 all-users 安装则弹 UAC。
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UsePreviousAppDir=yes
AllowNoIcons=yes
OutputDir=..\dist\installer
OutputBaseFilename=AIVideoStudio-Setup-{#MyAppVersion}
Compression={#CompressionMode}
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
; 安装器自身使用品牌启动图标；停止快捷方式使用单独的 stop.ico。
SetupIconFile=icons\start.ico
CloseApplications=yes
RestartApplications=no
; 安装向导只展示面向用户的纯文本摘要；完整技术文档安装到 docs。
LicenseFile=..\packaging\LICENSE_NOTICE.txt
InfoBeforeFile=..\packaging\PRIVACY_NOTICE.txt
InfoAfterFile=..\packaging\THIRD_PARTY_NOTICE.txt
ShowLanguageDialog=no

[Languages]
Name: "chinesesimp"; MessagesFile: "Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加快捷方式："; Flags: unchecked
Name: "quicklaunchicon"; Description: "创建快速启动栏快捷方式"; GroupDescription: "附加快捷方式："; Flags: unchecked

[InstallDelete]
; 升级/覆盖安装前清理旧版本程序文件，避免 _internal 中残留旧 DLL 或已删除的
; 模块。用户数据保存在独立的本地应用数据目录，不在本段范围内。
Type: files; Name: "{app}\AIVideoStudio.exe"
Type: files; Name: "{app}\aivideo-cli.exe"
Type: files; Name: "{app}\yt-dlp.exe"
Type: files; Name: "{app}\stop.ico"
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\THIRD_PARTY_BUNDLE"
Type: filesandordirs; Name: "{app}\docs"

[Files]
; PyInstaller onedir 产物（AIVideoStudio.exe + _internal/）。
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; skill 由 PyInstaller 落在 _internal\skill；安装根保留副本供 CLI 与外部 Agent 发现。
Source: "{#DistDir}\_internal\skill\*"; DestDir: "{app}\skill"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist
; 停止快捷方式图标；启动图标已嵌入 AIVideoStudio.exe。
Source: "icons\stop.ico"; DestDir: "{app}"; Flags: ignoreversion
; 用户默认阅读纯文本说明；完整 Markdown 政策与技术清单保留在 docs。
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "PRIVACY_NOTICE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "THIRD_PARTY_NOTICE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "PRIVACY_NOTICE.txt"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "THIRD_PARTY_NOTICE.txt"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\PRIVACY.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "LICENSE_NOTICE.txt"; DestDir: "{app}\docs"; Flags: ignoreversion
; GPL/LGPL 对应源码获取说明；由 packaging/make_source_offer.py 生成。
; 缺失时 Inno 编译失败，避免发布没有源码提供方式的 GPL 安装包。
Source: "{#SourceOfferFile}"; DestDir: "{app}"; DestName: "SOURCE_OFFER.md"; Flags: ignoreversion
Source: "{#SourceOfferFile}"; DestDir: "{app}\docs"; DestName: "SOURCE_OFFER.md"; Flags: ignoreversion
Source: "..\TRADEMARK.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\CONTRIBUTING.md"; DestDir: "{app}\docs"; Flags: ignoreversion
; collect_notices.py 生成的逐包许可全文；缺 MANIFEST.json 时脚本已在开头
; 通过 #ifnexist 阻断编译。
Source: "..\THIRD_PARTY_BUNDLE\*"; DestDir: "{app}\THIRD_PARTY_BUNDLE"; Excludes: "compliance_report.json"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\{#MyAppName} 停止服务"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--stop"; IconFilename: "{app}\stop.ico"; Flags: runminimized
Name: "{autoprograms}\{#MyAppName} 隐私政策"; Filename: "{app}\docs\PRIVACY_NOTICE.txt"
Name: "{autoprograms}\{#MyAppName} 第三方许可"; Filename: "{app}\docs\THIRD_PARTY_NOTICE.txt"
Name: "{autoprograms}\{#MyAppName} 源码获取"; Filename: "{app}\docs\SOURCE_OFFER.md"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userappdata}\Microsoft\Internet Explorer\Quick Launch\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: quicklaunchicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\docs\PRIVACY_NOTICE.txt"; Description: "查看隐私政策"; Flags: shellexec postinstall skipifsilent unchecked
Filename: "{app}\docs\THIRD_PARTY_NOTICE.txt"; Description: "查看第三方许可"; Flags: shellexec postinstall skipifsilent unchecked
Filename: "{app}\docs\SOURCE_OFFER.md"; Description: "查看源码获取说明"; Flags: shellexec postinstall skipifsilent unchecked

[UninstallRun]
; 卸载前先走安全停止契约：只终止 runtime.json 记录且身份匹配的实例。
Filename: "{app}\{#MyAppExeName}"; Parameters: "--stop"; RunOnceId: "StopAIVideoStudio"; Flags: runhidden

[Code]
var
  CompliancePage: TWizardPage;
  ComplianceText: TNewStaticText;

{ 第三方许可展示页：只提供用户需要的位置与权利说明，不展示构建或审计信息。 }
procedure InitializeWizard;
begin
  CompliancePage := CreateCustomPage(
    wpLicense,
    '第三方软件与许可',
    '第三方组件的许可说明和对应源码获取方式会随软件安装。');
  ComplianceText := TNewStaticText.Create(WizardForm);
  ComplianceText.Parent := CompliancePage.Surface;
  ComplianceText.Left := 0;
  ComplianceText.Top := 0;
  ComplianceText.Width := CompliancePage.SurfaceWidth;
  ComplianceText.Height := CompliancePage.SurfaceHeight;
  ComplianceText.WordWrap := True;
  ComplianceText.Caption :=
    '本项目原创代码采用 GNU GPL v3（或任何更新版本）；GPL 全功能源码可用。' + #13#10 +
    '官方构建不设授权码，不运行激活服务器，不做功能锁。' + #13#10 +
    '商业授权不改变 GPL 与第三方许可授予你的权利。' + #13#10 + #13#10 +
    'FFmpeg、RapidOCR、yt-dlp 等第三方组件分别适用其自身许可。' + #13#10 + #13#10 +
    '安装后可查看第三方软件与许可摘要：' + #13#10 +
    '  安装目录\docs\THIRD_PARTY_NOTICE.txt' + #13#10 + #13#10 +
    '各组件的许可全文与收集清单位于：' + #13#10 +
    '  安装目录\THIRD_PARTY_BUNDLE' + #13#10 + #13#10 +
    'GPL/LGPL 组件的对应源码获取说明位于：' + #13#10 +
    '  安装目录\docs\SOURCE_OFFER.md' + #13#10 + #13#10 +
    '也可以从开始菜单打开“第三方许可”“源码获取”和“隐私政策”。';
end;

{ 卸载：程序目录由 Inno 删除；用户数据目录单独询问，默认保留。
  只有用户明确选择“否”时才递归删除本地应用数据目录。 }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\AIVideoStudio');
    if DirExists(DataDir) then
    begin
      if MsgBox(
        '是否保留用户数据？' + #13#10 + #13#10 +
        '保留：任务数据库、配置、密钥密文、日志与模型缓存都会留在' + #13#10 +
        DataDir + #13#10 + #13#10 +
        '删除：将永久移除上述目录，且无法恢复。' + #13#10 + #13#10 +
        '选择“是”保留，选择“否”删除。',
        mbConfirmation, MB_YESNO) = IDNO then
      begin
        DelTree(DataDir, True, True, True);
      end;
    end;
  end;
end;
