[CmdletBinding()]
param(
    [ValidateSet('Check','Dev','Build')][string]$Mode='Check',
    [ValidatePattern('^[a-z0-9-]+$')][string]$Batch='project-single-entry-20261022-001'
)

. (Join-Path $PSScriptRoot 'project-exe-retirement.ps1')

function Assert-ProjectSource([string]$RepoRoot,$Manifest) {
    if(!$Manifest.files -or !$Manifest.files.Count){throw '构建源码清单缺失'}
    foreach($file in $Manifest.files) {
        $full=Get-ProjectSafePath $RepoRoot (Join-Path $RepoRoot $file.path)
        if((Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash -ne $file.sha256){throw '源码已偏离构建检查点，未构建或替换'}
    }
}

function Assert-ProjectStorageInput($Manifest) {
    if($Manifest.noteStorage -cne 'repository-v1'){throw '本批项目存储方案缺失或不一致，未构建或替换'}
    foreach($path in @('BillNote_frontend/vite.project.config.ts','BillNote_frontend/src-tauri/src/project_runtime.rs','backend/bilinote_runtime/note_repository/binding.py')) {
        if($path -cnotin $Manifest.files.path){throw '新仓库必要构建输入缺失，未构建或替换'}
    }
}

function Assert-ProjectReplacementInput([string]$RepoRoot,$Manifest) {
    if($Manifest -isnot [Collections.IDictionary] -or $Manifest.Count -ne 4 -or
        $Manifest.format -cne 'bilinote-project-replacement-input-v1' -or
        $Manifest.path -cne 'artifacts/project-desktop/BiliNoteProject.exe' -or
        ($Manifest.bytes -isnot [int] -and $Manifest.bytes -isnot [long]) -or
        $Manifest.bytes -le 0 -or $Manifest.sha256 -isnot [string] -or
        $Manifest.sha256 -notmatch '^[A-Fa-f0-9]{64}$'){throw '本次固定入口替换输入无效，未构建或回收'}
    $full=Get-ProjectSafePath $RepoRoot (Join-Path $RepoRoot $Manifest.path)
    $item=Get-Item -LiteralPath $full -Force -ErrorAction Stop
    if($item.PSIsContainer -or $item.Length -ne $Manifest.bytes -or
        (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash -ne $Manifest.sha256){
        throw '固定入口与本次明确输入不一致，未回收或替换'
    }
}

function Invoke-ProjectDesktop {
    $root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $frontend=Join-Path $root 'BillNote_frontend'
    $fixed=Get-ProjectSafePath $root (Join-Path $root 'artifacts/project-desktop/BiliNoteProject.exe')
    if($Mode -eq 'Check') {
        @{profile='development';noteStorage='repository-v1';fixedEntry=$fixed;backend=8484;agent=2024;frontend=3015;
            prepared=(Test-Path -LiteralPath (Join-Path $root '.local-data/development/profile.json'));
            freeGiB=[math]::Round((Get-PSDrive D).Free/1GB,2);releaseReady=$false} | ConvertTo-Json
        return
    }
    Assert-ProjectIdle $root
    $cargo='D:\software\rust\.cargo'
    $rustup='D:\software\rust\.rustup'
    $toolchain='stable-x86_64-pc-windows-msvc'
    $rustc=Join-Path $rustup "toolchains/$toolchain/bin/rustc.exe"
    if(!(Test-Path -LiteralPath $rustc)){throw '既有Rust工具链不完整，不自动安装'}
    $node=(Get-Command node -ErrorAction Stop).Source
    $env:CARGO_HOME=$cargo
    $env:RUSTUP_HOME=$rustup
    $env:RUSTUP_TOOLCHAIN=$toolchain
    $env:CARGO_BUILD_JOBS='1'
    $env:CARGO_NET_OFFLINE='true'
    $env:PYTHONIOENCODING='utf-8'
    $env:PATH=(Join-Path $cargo 'bin')+';'+$env:PATH
    Push-Location -LiteralPath $frontend
    try {
        if($Mode -eq 'Dev') {
            if(!(Test-Path -LiteralPath (Join-Path $root '.local-data/development/profile.json'))){throw '项目资料未准备，未启动'}
            & $node 'node_modules/@tauri-apps/cli/tauri.js' dev --config src-tauri/tauri.project.conf.json -- --locked --offline
            if($LASTEXITCODE -ne 0){throw '项目开发启动失败'}
            return
        }
        $batchRoot=Get-ProjectSafePath $root (Join-Path $root ".planning/learning-agent-implementation-20261019-001/$Batch")
        if(!(Test-Path -LiteralPath $batchRoot -PathType Container)){throw '构建批次未准备，不自动建立未知批次'}
        $started=Join-Path $batchRoot 'build-started.json'
        $record=Join-Path $batchRoot 'build.json'
        $log=Join-Path $batchRoot 'build.log'
        foreach($path in @($started,$record,$log)){if(Test-Path -LiteralPath $path){throw '本次尝试已存在，不覆盖或追加构建'}}
        if((Get-PSDrive D).Free -lt 2GB){throw '磁盘余量不足，不自动清理'}
        $manifest=Get-Content -LiteralPath (Join-Path $batchRoot 'source-build.json') -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
        $checkpoint=& git -C $root rev-parse refs/heads/codex/project-single-entry-baseline-20261022
        if($LASTEXITCODE -ne 0 -or $manifest.commit -ne $checkpoint){throw '构建清单与已批准源码检查点不一致'}
        Assert-ProjectSource $root $manifest
        Assert-ProjectStorageInput $manifest
        $shared=Get-ProjectSafePath $root (Join-Path $frontend 'src-tauri/target/release/app.exe')
        $before=@(foreach($path in @($fixed,$shared,(Join-Path $frontend 'src-tauri/target/release/app.pdb'),(Join-Path $frontend 'src-tauri/target/release/app.d'))) {
            if(Test-Path -LiteralPath $path){@{path=$path;bytes=(Get-Item -LiteralPath $path).Length;sha256=(Get-FileHash -LiteralPath $path).Hash}}
        })
        # 首次审计保留历史；每次替换只接受本批明确登记的旧固定入口。
        $replacementPath=Get-ProjectSafePath $root (Join-Path $batchRoot 'replacement-input.json')
        $replacement=Get-Content -LiteralPath $replacementPath -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
        $replacementHash=(Get-FileHash -LiteralPath $replacementPath -Algorithm SHA256).Hash
        Assert-ProjectReplacementInput $root $replacement
        $input=@{time=[DateTime]::UtcNow.ToString('o');sourceCommit=$manifest.commit;sourceManifestSha256=(Get-FileHash -LiteralPath (Join-Path $batchRoot 'source-build.json')).Hash;
            replacementInputSha256=$replacementHash;replacement=$replacement;
            node=(& $node --version);rust=(& $rustc --version);command='tauri build --config src-tauri/tauri.project.conf.json --no-bundle -- --locked --offline';
            profile='development';noteStorage='repository-v1';jobs=1;before=$before}
        Write-ProjectRecord $started $input
        $result=@{format='bilinote-project-build-v1';profile='development';noteStorage='repository-v1';replaced=$false;releaseReady=$false;sourceCommit=$manifest.commit;exitCode=$null}
        try {
            # 合并并保留原生输出；不为补日志重复构建。
            & $node 'node_modules/@tauri-apps/cli/tauri.js' build --config src-tauri/tauri.project.conf.json --no-bundle -- --locked --offline 2>&1 |
                Tee-Object -FilePath $log
            $result.exitCode=$LASTEXITCODE
            if($LASTEXITCODE -ne 0){throw '项目构建失败，保留旧可用入口，不自动重试'}
            Assert-ProjectSource $root $manifest
            if([Diagnostics.FileVersionInfo]::GetVersionInfo($shared).ProductName -ne 'BiliNoteProject'){throw '构建产物不是项目配置'}
            $outputHash=(Get-FileHash -LiteralPath $shared).Hash
            Assert-ProjectIdle $root
            if((Get-FileHash -LiteralPath $replacementPath -Algorithm SHA256).Hash -ne $replacementHash){throw '本次替换输入在构建期间变化，保留旧入口'}
            Assert-ProjectReplacementInput $root $replacement
            if(Test-Path -LiteralPath $fixed) {
                $old=@($before | Where-Object path -eq $fixed)
                if($old.Count -ne 1){throw '旧固定入口来源不明，未替换'}
                Write-ProjectRecord (Join-Path $batchRoot 'replacement-started.json') @{path=$fixed;sha256=$old[0].sha256;recovery='Windows系统回收站；尚未复制新程序时可手动还原'}
                Move-ProjectExeToRecycleBin $root $fixed $old[0].sha256 -AllowFixedEntryReplacement
            }
            # 跨回收与复制不是原子事务；失败保留共享新产物及系统回收站旧入口。
            [IO.File]::Copy($shared,$fixed,$false)
            if((Get-FileHash -LiteralPath $fixed).Hash -ne $outputHash){throw '固定入口复制摘要不一致，停止'}
            $result.replaced=$true
            $result.output=@{path=$fixed;bytes=(Get-Item -LiteralPath $fixed).Length;sha256=$outputHash}
        } catch {
            $result.failure=$_.Exception.Message
            throw
        } finally {Write-ProjectRecord $record $result}
        $result | ConvertTo-Json -Depth 6
    } finally {Pop-Location}
}

if($MyInvocation.InvocationName -ne '.'){$ErrorActionPreference='Stop';Invoke-ProjectDesktop}
