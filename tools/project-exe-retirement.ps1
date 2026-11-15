[CmdletBinding()]
param(
    [Alias('Mode')][ValidateSet('Audit','Retire')][string]$RetirementMode='Audit',
    [Alias('Batch')][string]$RetirementBatch='project-single-entry-20261022-001',
    [switch]$DesktopAccepted
)

function Get-ProjectSafePath([string]$RepoRoot,[string]$Path) {
    $root=[IO.Path]::GetFullPath($RepoRoot).TrimEnd('\','/')
    $full=[IO.Path]::GetFullPath($Path,$root)
    if(!$full.StartsWith($root+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {
        throw '路径超出明确项目范围'
    }
    $cursor=$full
    while($cursor -and $cursor.Length -ge $root.Length) {
        if(Test-Path -LiteralPath $cursor) {
            $item=Get-Item -LiteralPath $cursor -Force
            if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw '路径含重解析点，保持原文件'}
        }
        if($cursor -eq $root){break}
        $cursor=[IO.Path]::GetDirectoryName($cursor)
    }
    return $full
}

function Assert-ProjectIdle([string]$RepoRoot) {
    $listeners=@(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -in 3015,8484,2024)
    if($listeners.Count){throw '项目端口未退出；不关闭任何进程'}
    $processes=@(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        ($_.ExecutablePath -and ($_.ExecutablePath.StartsWith((Join-Path $RepoRoot 'artifacts/project-desktop'),[StringComparison]::OrdinalIgnoreCase) -or
          $_.ExecutablePath -eq (Join-Path $RepoRoot 'BillNote_frontend/src-tauri/target/release/app.exe'))) -or
        ($_.Name -match '^(python(w)?|node|cargo|rustc|BiliNoteProject|app)\.exe$' -and $_.CommandLine -and $_.CommandLine.Contains($RepoRoot))
    })
    if($processes.Count){throw '项目进程或构建仍在运行；请正常保存退出'}
    $lock=Join-Path $RepoRoot '.local-data/development/runtime.lock'
    if(Test-Path -LiteralPath $lock){
        $null=Get-ProjectSafePath $RepoRoot $lock
        $handle=[IO.File]::Open($lock,'Open','ReadWrite','None')
        $handle.Dispose()
    }
}

function Write-ProjectRecord([string]$Path,$Value) {
    $text=$Value | ConvertTo-Json -Depth 12
    $stream=[IO.File]::Open($Path,'CreateNew','Write','None')
    try {
        $bytes=[Text.UTF8Encoding]::new($false).GetBytes($text)
        $stream.Write($bytes,0,$bytes.Length)
        $stream.Flush($true)
    } finally {$stream.Dispose()}
}

function Send-ProjectFileToRecycleBin([string]$Path) {
    if(!('BiliNoteProjectRecycle' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class BiliNoteProjectRecycle {
    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItem { }
    [ComImport, Guid("947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IFileOperation {
        void Advise(IntPtr sink, out uint cookie);
        void Unadvise(uint cookie);
        [PreserveSig] int SetOperationFlags(uint flags);
        void SetProgressMessage([MarshalAs(UnmanagedType.LPWStr)] string message);
        void SetProgressDialog(IntPtr dialog);
        void SetProperties(IntPtr changes);
        void SetOwnerWindow(IntPtr window);
        void ApplyPropertiesToItem(IShellItem item);
        void ApplyPropertiesToItems(IntPtr items);
        void RenameItem(IShellItem item, [MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr sink);
        void RenameItems(IntPtr items, [MarshalAs(UnmanagedType.LPWStr)] string name);
        void MoveItem(IShellItem item, IShellItem target, [MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr sink);
        void MoveItems(IntPtr items, IShellItem target);
        void CopyItem(IShellItem item, IShellItem target, [MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr sink);
        void CopyItems(IntPtr items, IShellItem target);
        [PreserveSig] int DeleteItem(IShellItem item, IntPtr sink);
        void DeleteItems(IntPtr items);
        void NewItem(IShellItem target, uint attributes, [MarshalAs(UnmanagedType.LPWStr)] string name,
            [MarshalAs(UnmanagedType.LPWStr)] string templateName, IntPtr sink);
        [PreserveSig] int PerformOperations();
        [PreserveSig] int GetAnyOperationsAborted([MarshalAs(UnmanagedType.Bool)] out bool aborted);
    }
    [DllImport("shell32.dll", CharSet=CharSet.Unicode, PreserveSig=true)]
    static extern int SHCreateItemFromParsingName(string path, IntPtr context, ref Guid iid, out IShellItem item);
    public static void SendToRecycleBin(string path) {
        if(Environment.OSVersion.Version < new Version(6,2)) throw new PlatformNotSupportedException("需要支持强制回收的Windows版本");
        IFileOperation operation=null;
        IShellItem item=null;
        try {
            operation=(IFileOperation)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("3AD05575-8857-4850-9277-11B85BDB8E09")));
            // 强制回收、记录撤销、静默、无错误界面及遇错立即停止；不允许直接销毁降级。
            const uint FOFX_RECYCLEONDELETE=0x00080000;
            Marshal.ThrowExceptionForHR(operation.SetOperationFlags(FOFX_RECYCLEONDELETE | 0x20000000 | 0x00100000 | 0x0400 | 0x0010 | 0x0004));
            Guid iid=new Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE");
            Marshal.ThrowExceptionForHR(SHCreateItemFromParsingName(path, IntPtr.Zero, ref iid, out item));
            Marshal.ThrowExceptionForHR(operation.DeleteItem(item, IntPtr.Zero));
            Marshal.ThrowExceptionForHR(operation.PerformOperations());
            bool aborted;
            Marshal.ThrowExceptionForHR(operation.GetAnyOperationsAborted(out aborted));
            if(aborted) throw new InvalidOperationException("系统回收被中止");
        } finally {
            if(item!=null) Marshal.FinalReleaseComObject(item);
            if(operation!=null) Marshal.FinalReleaseComObject(operation);
        }
    }
}
'@
    }
    [BiliNoteProjectRecycle]::SendToRecycleBin($Path)
}

function Move-ProjectExeToRecycleBin {
    param([string]$RepoRoot,[string]$Path,[string]$ExpectedHash,
        [switch]$AllowFixedEntryReplacement,[scriptblock]$Sender)
    $full=Get-ProjectSafePath $RepoRoot $Path
    $relative=[IO.Path]::GetRelativePath($RepoRoot,$full).Replace('\','/')
    if($relative -notmatch '^(artifacts/project-desktop/|\.planning/)' -or [IO.Path]::GetExtension($full) -ne '.exe') {
        throw '只接受已核验的项目或历史主程序文件'
    }
    if($relative -eq 'artifacts/project-desktop/BiliNoteProject.exe' -and !$AllowFixedEntryReplacement){throw '当前固定入口受保护'}
    # 独占打开核验摘要和占用；发送前关闭句柄，系统回收失败绝不降级删除。
    $handle=[IO.File]::Open($full,'Open','Read','None')
    try {
        $digest=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($handle))
        if($digest -ne $ExpectedHash){throw '程序摘要已变化，保持原文件'}
    } finally {$handle.Dispose()}
    $null=Get-ProjectSafePath $RepoRoot $full
    if($Sender){& $Sender $full}
    else {Send-ProjectFileToRecycleBin $full}
    if(Test-Path -LiteralPath $full){throw '系统回收未完成，停止后续操作'}
}

function Invoke-ProjectRetirement {
    $root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    if($RetirementBatch -ne 'project-single-entry-20261022-001'){throw '未批准的回收批次'}
    $batchRoot=Get-ProjectSafePath $root (Join-Path $root ".planning/learning-agent-implementation-20261019-001/$RetirementBatch")
    $auditPath=Join-Path (Split-Path $batchRoot) 'project-single-entry-audit-20261022-001.md'
    $audit=Get-Content -LiteralPath $auditPath -Raw -Encoding utf8
    $candidateRows=[regex]::Matches($audit,'\| \d+ \| \[[^\r\n]*?\]\(([^)]+)\) \| ([\d,]+) \| `?([A-Fa-f0-9]{64})`? \| ([^\r\n|]+)\|')
    if($candidateRows.Count -ne 58){throw '原58项精确清单不完整，未回收'}
    Assert-ProjectIdle $root
    $resultPath=Join-Path $batchRoot 'retirement.json'
    if($RetirementMode -eq 'Retire') {
        if(!$DesktopAccepted){throw '尚未明确完成人工桌面验收'}
        if(Test-Path -LiteralPath $resultPath){throw '回收结果已存在，不自动追加'}
        $build=Get-Content -LiteralPath (Join-Path $batchRoot 'build.json') -Raw | ConvertFrom-Json -AsHashtable
        $fixed=Get-ProjectSafePath $root (Join-Path $root 'artifacts/project-desktop/BiliNoteProject.exe')
        if(!$build.replaced -or (Get-FileHash -LiteralPath $fixed).Hash -ne $build.output.sha256){throw '唯一入口尚未核验通过'}
        Write-ProjectRecord (Join-Path $batchRoot 'retirement-started.json') @{time=[DateTime]::UtcNow.ToString('o');desktopAccepted=$true}
    }
    # 当前源码和构建工具的直接路径引用是保留证据，旧报告链接不算运行依赖。
    Push-Location -LiteralPath $root
    try {
        $dependencyFiles=@(& rg --files backend/app backend/bilinote_runtime BillNote_frontend/src BillNote_frontend/src-tauri/src tools |
            Where-Object {$_ -match '\.(py|tsx?|rs|ps1|json|iss)$'})
        if($LASTEXITCODE -ne 0){throw '当前依赖核验不完整'}
        $dependencies=@($dependencyFiles | ForEach-Object { [IO.File]::ReadAllText((Join-Path $root $_)) }) -join "`n"
    } finally {Pop-Location}
    $rows=[Collections.Generic.List[object]]::new()
    $failed=$false
    foreach($candidate in $candidateRows) {
        $path=$candidate.Groups[1].Value
        $row=@{path=$path;status='retained';reason='尚未核验'}
        try {
            $full=Get-ProjectSafePath $root $path
            $relative=[IO.Path]::GetRelativePath($root,$full).Replace('\','/')
            if($relative -eq 'artifacts/project-desktop/BiliNoteProject.exe'){$row.reason='固定入口保护'}
            elseif(!(Test-Path -LiteralPath $full)){$row.reason='文件已不存在，不扩大搜索'}
            elseif((Get-Item -LiteralPath $full).Length -ne [long]($candidate.Groups[2].Value.Replace(',','')) -or
                (Get-FileHash -LiteralPath $full).Hash -ne $candidate.Groups[3].Value){$row.reason='大小或摘要变化'}
            elseif($dependencies.Contains($relative) -or $dependencies.Contains($relative.Replace('/','\')) -or $dependencies.Contains($full)){$row.reason='当前源码或构建仍引用'}
            else {
                $row.reason='精确旧主程序，尚须核对动态构建依赖'
                $row.status='candidate'
                # 自动直接引用检查不能证明无动态路径依赖；只有经人工核对的条目才送回收站。
                if($RetirementMode -eq 'Retire') {
                    $approval=Get-Content -LiteralPath (Join-Path $batchRoot 'retirement-reviewed.json') -Raw | ConvertFrom-Json -AsHashtable
                    if($approval.files -contains $relative) {
                        Assert-ProjectIdle $root
                        Move-ProjectExeToRecycleBin $root $full $candidate.Groups[3].Value
                        $row.status='recycled';$row.reason='依赖已逐项核对，系统回收完成'
                    } else {$row.reason='动态依赖未确认，保持'}
                }
            }
        } catch {$row.reason='占用、路径或回收异常，停止且不改渠道';$row.status='stopped';$failed=$true}
        $rows.Add($row)
        if($failed){break}
    }
    $result=@{format='bilinote-project-retirement-v1';mode=$RetirementMode;items=@($rows.ToArray());physicalBytesFreed=$null;complete=(!$failed -and $rows.Count -eq 58)}
    if($RetirementMode -eq 'Retire'){Write-ProjectRecord $resultPath $result}
    $result | ConvertTo-Json -Depth 6
    if($failed){throw '本次回收核验或发送失败，已停止，无永久删除'}
}

if($MyInvocation.InvocationName -ne '.'){$ErrorActionPreference='Stop';Invoke-ProjectRetirement}
