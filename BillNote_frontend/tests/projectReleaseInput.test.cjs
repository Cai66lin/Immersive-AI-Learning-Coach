const test = require('node:test')
const assert = require('node:assert/strict')
const { fs, path, root, run, literal } = require('./helpers/projectTools.cjs')
const script = path.join(root, 'tools/verify-release-input.ps1')
test('生产输入契约保留来源、正式Agent及兼容门禁，不能只改profile放行', () => {
  assert.match(run(`. ${literal(script)}
    $m=@{format='bilinote-release-input-v1';profile='production';sourceCommit=('a'*40);releaseReady=$true;
      gates=@{agentDistribution=$true;persistence=$true;compatibility=$true;desktop=$true};files=@(@{path='app.exe';sha256=('A'*64);bytes=1})}
    Assert-ReleaseDocument $m
    foreach($k in @('agentDistribution','persistence','compatibility','desktop')) {
      $m.gates[$k]=$false
      try { Assert-ReleaseDocument $m; throw '错误放行' } catch { if($_.Exception.Message -eq '错误放行'){throw} }
      $m.gates[$k]=$true
    }
    $m.profile='development'
    try { Assert-ReleaseDocument $m; throw '错误放行' } catch { if($_.Exception.Message -eq '错误放行'){throw}; '门禁通过' }`), /门禁通过/)
})
test('旧Inno调用立即拒绝，不再默认从共享release收取程序', () => {
  const source = fs.readFileSync(path.join(root, 'tools/BiliNote_full_setup.iss'), 'utf8')
  assert.match(source, /#error.*正式发布门禁/)
  assert.doesNotMatch(source, /#define SrcRoot "\.\.\\BillNote_frontend\\src-tauri\\target\\release"/)
})
test('私有文件、路径穿越、重复条目和伪布尔门禁一律拒绝', () => {
  assert.match(run(`. ${literal(script)}
    $m=@{format='bilinote-release-input-v1';profile='production';sourceCommit=('a'*40);releaseReady=$true;
      gates=@{agentDistribution=$true;persistence=$true;compatibility=$true;desktop=$true};files=@()}
    foreach($p in @('../app.exe','C:/app.exe','data/private.txt','settings/key.dpapi','.env','x/../../app.exe')) {
      $m.files=@(@{path=$p;sha256=('a'*64);bytes=1})
      try {Assert-ReleaseDocument $m; throw '错误放行'} catch {if($_.Exception.Message -eq '错误放行'){throw}}
    }
    $f=@{path='app.exe';sha256=('a'*64);bytes=1};$m.files=@($f,$f)
    try {Assert-ReleaseDocument $m; throw '错误放行'} catch {if($_.Exception.Message -eq '错误放行'){throw}}
    $m.files=@($f);$m.gates.desktop='true'
    try {Assert-ReleaseDocument $m; throw '错误放行'} catch {if($_.Exception.Message -eq '错误放行'){throw}}
    '拒绝通过'`), /拒绝通过/)
})
test('未准备的发布输入只核验失败，不生成凭空通过标记', () => {
  const source = fs.readFileSync(script, 'utf8')
  assert.match(source, /Get-FileHash/)
  assert.match(source, /BiliNoteProject/)
  assert.match(source, /_internal/)
  assert.match(source, /learning-agent/)
  assert.doesNotMatch(source, /Out-File|Set-Content|Copy-Item|Start-Process/)
})

test('空的公开Python模块允许登记，负数小数布尔和字符串大小仍拒绝', () => {
  assert.match(run(`. ${literal(script)}
    $m=@{format='bilinote-release-input-v1';profile='production';sourceCommit=('a'*40);releaseReady=$true;
      gates=@{agentDistribution=$true;persistence=$true;compatibility=$true;desktop=$true};
      files=@(@{path='learning-agent/backend/__init__.py';sha256=('a'*64);bytes=0})}
    Assert-ReleaseDocument $m
    foreach($size in @(-1,1.5,$true,'0')) {
      $m.files[0].bytes=$size
      try {Assert-ReleaseDocument $m;throw '错误放行'} catch {if($_.Exception.Message -eq '错误放行'){throw}}
    }
    '整数核对通过'`), /整数核对通过/)
})
