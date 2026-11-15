const test = require('node:test')
const assert = require('node:assert/strict')
const { fs, path, root, run, fixture, literal } = require('./helpers/projectTools.cjs')
const script = path.join(root, 'tools/project-desktop.ps1')

test('合成构建测试必须指定计划内fixtures根，错误根在写入前拒绝', () => {
  const vm = require('node:vm')
  const file = path.join(__dirname, 'helpers/projectTools.cjs')
  const source = fs.readFileSync(file, 'utf8')
  for (const value of [undefined, path.join(root, '.local-data/development'), path.join(root, '.planning/unknown'),
    path.join(root, '.planning/learning-agent-implementation-20261019-001/no-fixtures')]) {
    const context = { require, __dirname: path.dirname(file), module: { exports: {} },
      process: { env: value ? { BILINOTE_PROJECT_TEST_ROOT: value } : {} } }
    assert.throws(() => vm.runInNewContext(source, context), /必须显式指定|合成测试根越界/)
  }
  const dir = fixture()
  const junction = path.join(dir, 'junction')
  fs.symlinkSync(path.join(dir, 'missing'), junction, 'junction')
  const context = { require, __dirname: path.dirname(file), module: { exports: {} },
    process: { env: { BILINOTE_PROJECT_TEST_ROOT: junction } } }
  assert.throws(() => vm.runInNewContext(source, context), /重解析路径/)
})

test('构建只更新固定入口，不再接受历史编号或依赖旧诊断EXE', () => {
  const source = fs.readFileSync(script, 'utf8')
  assert.doesNotMatch(source, /OutputSubdirectory|BuildSequence|ui-empty-before-003|ui-header-before-002/)
  assert.match(source, /artifacts\/project-desktop\/BiliNoteProject\.exe/)
  assert.match(source, /build-started\.json/)
  assert.match(source, /--no-bundle -- --locked --offline/)
  assert.match(source, /CARGO_BUILD_JOBS='1'/)
  assert.ok(source.indexOf('Write-ProjectRecord $started') < source.indexOf("& $node 'node_modules/@tauri-apps/cli/tauri.js' build"))
  assert.ok(source.indexOf('构建失败') < source.indexOf('Move-ProjectExeToRecycleBin'))
})

test('源码摘要核对拒绝变更，不读取业务数据', () => {
  const dir = fixture()
  fs.writeFileSync(path.join(dir, 'source.txt'), '合成源码')
  const output = run(`. ${literal(script)}
    $r=${literal(dir)}
    $m=@{files=@(@{path='source.txt';sha256=(Get-FileHash -LiteralPath (Join-Path $r 'source.txt')).Hash})}
    Assert-ProjectSource $r $m
    $m.files[0].sha256='0'*64
    try { Assert-ProjectSource $r $m; throw '错误放行' } catch { if($_.Exception.Message -eq '错误放行'){throw}; '已拒绝变化' }`)
  assert.match(output, /已拒绝变化/)
})

test('包命令保持普通构建含义，仅项目桌面命令指向统一工具', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(root, 'BillNote_frontend/package.json'), 'utf8'))
  assert.equal(pkg.scripts.build, 'vite build')
  assert.match(pkg.scripts['project:build'], /project-desktop\.ps1.*-Mode Build/)
})

test('本批明确的固定入口替换输入可复核，不依赖首次审计的历史摘要', () => {
  const dir = fixture()
  fs.mkdirSync(path.join(dir, 'artifacts/project-desktop'), { recursive: true })
  fs.writeFileSync(path.join(dir, 'artifacts/project-desktop/BiliNoteProject.exe'), '合成旧入口')
  const output = run(`. ${literal(script)}
    $r=${literal(dir)}
    $p=Join-Path $r 'artifacts/project-desktop/BiliNoteProject.exe'
    $m=@{format='bilinote-project-replacement-input-v1';path='artifacts/project-desktop/BiliNoteProject.exe';bytes=(Get-Item -LiteralPath $p).Length;sha256=(Get-FileHash -LiteralPath $p).Hash}
    Assert-ProjectReplacementInput $r $m
    '本批入口已核验'`)
  assert.match(output, /本批入口已核验/)
})

test('替换输入缺失、越界、大小或摘要失配及构建期间变化均拒绝', () => {
  const dir = fixture()
  fs.mkdirSync(path.join(dir, 'artifacts/project-desktop'), { recursive: true })
  fs.writeFileSync(path.join(dir, 'artifacts/project-desktop/BiliNoteProject.exe'), '合成旧入口')
  const output = run(`. ${literal(script)}
    $r=${literal(dir)}
    $p=Join-Path $r 'artifacts/project-desktop/BiliNoteProject.exe'
    $m=@{format='bilinote-project-replacement-input-v1';path='artifacts/project-desktop/BiliNoteProject.exe';bytes=(Get-Item -LiteralPath $p).Length;sha256=(Get-FileHash -LiteralPath $p).Hash}
    function Assert-Rejected($value) {
      try { Assert-ProjectReplacementInput $r $value; throw '错误放行' }
      catch { if($_.Exception.Message -eq '错误放行'){throw} }
    }
    Assert-Rejected $null
    foreach($field in @('format','path','bytes','sha256')) {
      $bad=$m.Clone();$bad.Remove($field);Assert-Rejected $bad
    }
    foreach($path in @('../BiliNoteProject.exe','artifacts/project-desktop/../BiliNoteProject.exe','artifacts/project-desktop/another.exe')) {
      $bad=$m.Clone();$bad.path=$path;Assert-Rejected $bad
    }
    foreach($bytes in @(-1,0,'12',$true,1.5,999999)) {
      $bad=$m.Clone();$bad.bytes=$bytes;Assert-Rejected $bad
    }
    foreach($hash in @('',('0'*64),'not-a-hash')) {
      $bad=$m.Clone();$bad.sha256=$hash;Assert-Rejected $bad
    }
    $bad=$m.Clone();$bad.format='other';Assert-Rejected $bad
    Assert-ProjectReplacementInput $r $m
    [IO.File]::WriteAllText($p,'构建期间出现另一个入口')
    Assert-Rejected $m
    '无效或变化输入均拒绝'`)
  assert.match(output, /无效或变化输入均拒绝/)
})

test('构建前和发送系统回收站前都核验本批输入，历史58项不倒改', () => {
  const source = fs.readFileSync(script, 'utf8')
  const check = 'Assert-ProjectReplacementInput $root $replacement'
  const build = source.indexOf("& $node 'node_modules/@tauri-apps/cli/tauri.js' build")
  const first = source.indexOf(check)
  const last = source.lastIndexOf(check)
  assert.match(source, /replacement-input\.json/)
  assert.ok(first >= 0 && first < build)
  assert.ok(last > build && last < source.indexOf('Move-ProjectExeToRecycleBin'))
  assert.doesNotMatch(source, /fixedEvidence|旧入口不匹配原58项证据/)
})

test('新仓库构建必须登记一致存储方案并包含两端及权威输入', () => {
  const output = run(`. ${literal(script)}
    $paths=@('BillNote_frontend/vite.project.config.ts','BillNote_frontend/src-tauri/src/project_runtime.rs','backend/bilinote_runtime/note_repository/binding.py')
    $good=@{noteStorage='repository-v1';files=@($paths | ForEach-Object {@{path=$_}})}
    Assert-ProjectStorageInput $good
    foreach($value in @($null,'legacy','unknown','REPOSITORY-V1')) {
      $bad=$good.Clone();$bad.noteStorage=$value
      try {Assert-ProjectStorageInput $bad;throw '错误放行'} catch {if($_.Exception.Message -eq '错误放行'){throw}}
    }
    foreach($missing in $paths) {
      $bad=$good.Clone();$bad.files=@($good.files | Where-Object path -cne $missing)
      try {Assert-ProjectStorageInput $bad;throw '错误放行'} catch {if($_.Exception.Message -eq '错误放行'){throw}}
    }
    '缺失或不一致均拒绝'`)
  assert.match(output, /缺失或不一致均拒绝/)
  const source = fs.readFileSync(script, 'utf8')
  assert.ok(source.indexOf('Assert-ProjectStorageInput $manifest') < source.indexOf('Write-ProjectRecord $started'))
  assert.match(source, /noteStorage='repository-v1';jobs=1/)
})
