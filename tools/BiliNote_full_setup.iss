; BiliNote 完整安装包（内含 sidecar + cuDNN），单文件自包含。
; 2.5.0源码契约已接线；真实独立分发及安装验收尚未准入。
; 下方旧安装布局保留作历史参考；不能绕过本门禁直接发布。
#error 正式发布门禁尚未完成：禁止使用项目EXE或共享release打安装包，详见docs/build_desktop_package.md
; 完整构建链路说明见仓库 docs/build_desktop_package.md
; 注意：安装/升级只会覆盖程序文件（app/BiliNoteBackend/_internal），
;       不删除安装目录下的 data/config/note_results/static/logs 等用户数据。

#define AppName "BiliNote"
#define AppVersion "2.5.0"
#define Publisher "BiliNote"
#define AppExeName "app.exe"

; 后续正式发布批必须建立独立、完整核验输入后再批准接通此处。
#define SrcRoot "..\artifacts\release\not-ready"

[Setup]
AppId={{8A0B4E6D-9C7F-4D61-B5A8-1D4E7A2C9F01}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#Publisher}
DefaultDirName=D:\software\BiliNote
; 首次安装与覆盖升级均显示路径选择页，允许用户自行选择安装目录。
DisableDirPage=no
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=D:\software
OutputBaseFilename=BiliNote_{#AppVersion}_full_setup
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#AppName}
PrivilegesRequired=lowest
; 覆盖升级时不删除用户数据（data 等在 [Files] 中未包含，天然保留）
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; 程序本体（覆盖更新）
Source: "{#SrcRoot}\{#AppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\BiliNoteBackend.exe"; DestDir: "{app}"; Flags: ignoreversion
; 运行库（_internal，含 cuDNN 全套；体积大，flags 不含 compress? 仍压缩）
Source: "{#SrcRoot}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SrcRoot}\learning-agent\*"; DestDir: "{app}\learning-agent"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SrcRoot}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SrcRoot}\runtime-manifest.json"; DestDir: "{app}"; Flags: ignoreversion
; VC143 运行库（exe 根）：避免 onnxruntime 等 DLL 被 PATH 里 JDK 等旧 CRT 劫持导致加载失败
Source: "{#SrcRoot}\concrt140.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\msvcp140.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\msvcp140_1.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\msvcp140_2.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\msvcp140_atomic_wait.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\msvcp140_codecvt_ids.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\vccorlib140.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\vcruntime140.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\vcruntime140_1.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SrcRoot}\vcruntime140_threads.dll"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
