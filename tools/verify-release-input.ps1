[CmdletBinding()]
param([string]$Manifest)

function Assert-ReleaseDocument($Document) {
    if($Document.format -ne 'bilinote-release-input-v1' -or $Document.profile -ne 'production' -or
        $Document.releaseReady -isnot [bool] -or !$Document.releaseReady -or $Document.sourceCommit -notmatch '^[a-fA-F0-9]{40}$') {
        throw '不是经过准入的生产发布清单'
    }
    foreach($gate in @('agentDistribution','persistence','compatibility','desktop')) {
        if($Document.gates[$gate] -isnot [bool] -or !$Document.gates[$gate]){throw '正式Agent分发、持久化、兼容及桌面门禁尚未完成'}
    }
    if(!$Document.files -or $Document.files.Count -eq 0){throw '缺少完整程序输入清单'}
    $seen=@{}
    foreach($file in $Document.files) {
        if(!$file.path -or $file.path -match '(^|/)(\.\.?|\.env[^/]*|\.local-data|\.planning|data|config|logs|note_results|uploads|vector_db)(/|$)' -or
            $file.path -match '[:\\]' -or $file.path.StartsWith('/') -or $file.path -match '\.(dpapi|sqlite3?|db)$' -or
            $file.sha256 -notmatch '^[a-fA-F0-9]{64}$' -or
            ($file.bytes -isnot [int] -and $file.bytes -isnot [long] -and $file.bytes -isnot [System.Numerics.BigInteger]) -or
            $file.bytes -lt 0 -or $seen.ContainsKey($file.path.ToLowerInvariant())) {
            throw '发布清单含越界、私有资料、重复或不完整条目'
        }
        $seen[$file.path.ToLowerInvariant()]=$true
    }
}

function Invoke-ReleaseInputVerification {
    if(!$Manifest){throw '正式发布门禁：必须指定独立生产输入清单；当前第一阶段尚不可发布'}
    $root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    . (Join-Path $PSScriptRoot 'project-exe-retirement.ps1')
    $full=Get-ProjectSafePath $root $Manifest
    $releaseRoot=Join-Path $root 'artifacts/release'
    if(!$full.StartsWith($releaseRoot+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {
        throw '只接受独立artifacts/release输入，不接受共享release或项目EXE'
    }
    $document=Get-Content -LiteralPath $full -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
    Assert-ReleaseDocument $document
    $inputRoot=Split-Path $full
    $listed=@{}
    foreach($file in $document.files) {
        $item=Get-ProjectSafePath $inputRoot (Join-Path $inputRoot $file.path)
        if((Get-Item -LiteralPath $item).Length -ne $file.bytes -or (Get-FileHash -LiteralPath $item).Hash -ne $file.sha256){throw '发布程序与输入清单不匹配'}
        $listed[$file.path]=$true
    }
    if(!$listed['app.exe'] -or !$listed['BiliNoteBackend.exe'] -or !$listed['runtime-manifest.json'] -or
        !@($document.files | Where-Object path -like '_internal/*').Count -or
        !@($document.files | Where-Object path -like 'learning-agent/*').Count){throw '正式程序、后端、_internal或learning-agent分发不完整'}
    $identity=[Diagnostics.FileVersionInfo]::GetVersionInfo((Join-Path $inputRoot 'app.exe'))
    if($identity.ProductName -ne 'BiliNote' -or $identity.ProductName -eq 'BiliNoteProject'){throw '禁止将项目EXE作为生产安装包输入'}
    # 逐级枚举，拒绝重解析点；不跟随目录联接扫描其他环境。
    $pending=[Collections.Generic.Stack[string]]::new();$pending.Push($inputRoot)
    while($pending.Count) {
        foreach($item in Get-ChildItem -LiteralPath $pending.Pop() -Force) {
            $null=Get-ProjectSafePath $inputRoot $item.FullName
            if($item.PSIsContainer){$pending.Push($item.FullName)}
            elseif($item.FullName -ne $full -and !$listed[[IO.Path]::GetRelativePath($inputRoot,$item.FullName).Replace('\','/')]){throw '发布目录存在未登记文件'}
        }
    }
    @{verified=$true;profile='production';sourceCommit=$document.sourceCommit;installerEnabled=$false} | ConvertTo-Json
}

if($MyInvocation.InvocationName -ne '.'){$ErrorActionPreference='Stop';Invoke-ReleaseInputVerification}
