[CmdletBinding()]
param([string]$InputManifest)

function Get-ProductionBuildPlan([string]$RepoRoot, $Document) {
    . (Join-Path $PSScriptRoot 'project-exe-retirement.ps1')
    if($Document.format -ne 'bilinote-production-source-v1' -or $Document.version -ne '2.5.0' -or
        $Document.sourceCommit -notmatch '^[a-f0-9]{40}$' -or !$Document.files.Count) {
        throw '正式源码输入不完整'
    }
    $root=[IO.Path]::GetFullPath($RepoRoot).TrimEnd('\','/')
    $seen=@{}
    foreach($file in $Document.files) {
        if($file.path -match '[:\\]|(^|/)(\.\.?|\.env[^/]*|\.local-data|\.planning|node_modules|data)(/|$)' -or
            $file.path.StartsWith('/') -or $file.path -match '\.(dpapi|sqlite3?|db|pckl)$' -or
            $seen.ContainsKey($file.path.ToLowerInvariant())) {throw '正式源码含私有或重复输入'}
        $path=Get-ProjectSafePath $root (Join-Path $root $file.path)
        if(!(Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path).Length -ne $file.bytes -or
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $file.sha256) {throw '公开输入摘要已变化'}
        $seen[$file.path.ToLowerInvariant()]=$true
    }
    foreach($required in @('backend/main.py','backend/BiliNoteBackend.spec','backend/langgraph.production.json',
        'backend/requirements-learning-release.lock','BillNote_frontend/package.json',
        'BillNote_frontend/src-tauri/tauri.conf.json','tools/prepare-learning-runtime.py')) {
        if(!$seen[$required]){throw '缺少必要生产源码输入'}
    }
    $configuration=Get-Content -LiteralPath (Join-Path $root 'BillNote_frontend/src-tauri/tauri.conf.json') -Raw -Encoding utf8 | ConvertFrom-Json
    if($configuration.productName -ne 'BiliNote' -or $configuration.version -ne '2.5.0' -or
        $configuration.identifier -ne 'com.jefferyhuang.bilinote'){throw '生产桌面身份不符'}
    @{
        format='bilinote-production-build-plan-v1';version='2.5.0';sourceCommit=$Document.sourceCommit
        outputRoot=(Join-Path $root 'artifacts/release');minimumFreeBytes=2147483648
        backend=@('-B','-X','utf8','-m','PyInstaller','--noconfirm','BiliNoteBackend.spec')
        desktop=@('tauri','build','--no-bundle','--','--locked','--offline','-j','1')
        runtime=@('tools/prepare-learning-runtime.py','--inputs','<已批准组件清单>',
            '--source-root','<已批准本机发行资料根>','--destination','<独占生产分发目录>')
        requiredGates=@('agentDistribution','persistence','compatibility','desktop')
        installerEnabled=$false
    }
}

if($MyInvocation.InvocationName -ne '.') {
    $ErrorActionPreference='Stop'
    if(!$InputManifest){throw '请先提供已登记的生产公开输入；真实构建与组件取得需在发布批准入后执行'}
    $root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $document=Get-Content -LiteralPath $InputManifest -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
    Get-ProductionBuildPlan $root $document | ConvertTo-Json -Depth 8
}
