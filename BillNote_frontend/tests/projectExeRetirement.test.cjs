const test = require('node:test')
const assert = require('node:assert/strict')
const { fs, path, root, run, fixture, literal } = require('./helpers/projectTools.cjs')
const script = path.join(root, 'tools/project-exe-retirement.ps1')

test('路径核验拒绝越界和重解析祖先', () => {
  const dir = fixture()
  fs.mkdirSync(path.join(dir, 'inside'))
  fs.symlinkSync(path.join(dir, 'inside'), path.join(dir, 'junction'), 'junction')
  const out = run(`. ${literal(script)}
    $r=${literal(dir)}
    foreach($p in @((Join-Path $r '../outside.exe'),(Join-Path $r 'junction/new.exe'))) {
      try { Get-ProjectSafePath $r $p; throw '错误放行' } catch { if($_.Exception.Message -eq '错误放行'){throw} }
    }
    '路径拒绝通过'`)
  assert.match(out, /路径拒绝通过/)
})
test('固定入口、摘要变化及独占锁都阻止回收', () => {
  const dir = fixture()
  fs.mkdirSync(path.join(dir, 'artifacts/project-desktop'), { recursive: true })
  fs.writeFileSync(path.join(dir, 'artifacts/project-desktop/BiliNoteProject.exe'), '合成程序')
  const out = run(`. ${literal(script)}
    $r=${literal(dir)}; $p=Join-Path $r 'artifacts/project-desktop/BiliNoteProject.exe'
    $hash=(Get-FileHash -LiteralPath $p).Hash
    foreach($case in @('fixed','hash','locked')) {
      $allow=$case -ne 'fixed'; $h=if($case -eq 'hash'){'0'*64}else{$hash}
      $lock=$null
      if($case -eq 'locked'){$lock=[IO.File]::Open($p,'Open','Read','None')}
      try {
        try { Move-ProjectExeToRecycleBin $r $p $h -AllowFixedEntryReplacement:$allow -Sender {throw '不应发送'}; throw '错误放行' }
        catch { if($_.Exception.Message -in @('错误放行','不应发送')){throw} }
      } finally {if($lock){$lock.Dispose()}}
    }
    '保护通过'`)
  assert.match(out, /保护通过/)
})
test('只调用回收站发送器，失败不降级永久删除', () => {
  const dir = fixture()
  fs.mkdirSync(path.join(dir, '.planning/history'), { recursive: true })
  fs.writeFileSync(path.join(dir, '.planning/history/app.exe'), '合成旧程序')
  assert.match(run(`. ${literal(script)}
    $r=${literal(dir)}; $p=Join-Path $r '.planning/history/app.exe'; $h=(Get-FileHash -LiteralPath $p).Hash
    try { Move-ProjectExeToRecycleBin $r $p $h -Sender {throw '合成发送失败'}; throw '错误放行' }
    catch { if($_.Exception.Message -ne '合成发送失败'){throw} }
    if(!(Test-Path -LiteralPath $p)){throw '失败后文件消失'}
    Move-ProjectExeToRecycleBin $r $p $h -Sender {param($item) Remove-Item -LiteralPath $item}
    if(Test-Path -LiteralPath $p){throw '合成发送器未调用'}
    '发送边界通过'`), /发送边界通过/)
  const source = fs.readFileSync(script, 'utf8')
  assert.match(source, /SendToRecycleBin/)
  assert.doesNotMatch(source, /Remove-Item|Clear-RecycleBin|DeleteDirectory/)
})
test('回收默认只盘点，真实回收必须有桌面验收和逐项依赖核对', () => {
  const source = fs.readFileSync(script, 'utf8')
  assert.match(source, /RetirementMode='Audit'/)
  assert.match(source, /if\(!\$DesktopAccepted\)/)
  assert.match(source, /retirement-reviewed\.json/)
  assert.match(source, /\$approval\.files -contains \$relative/)
  assert.match(source, /\$candidateRows\.Count -ne 58/)
  assert.doesNotMatch(source, /\$matches\s*=/i)
  assert.match(source, /FOFX_RECYCLEONDELETE=0x00080000/)
  assert.match(source, /GetAnyOperationsAborted/)
})

test('Windows强制回收接口仅对本批微小合成文件验收，不触及旧程序', () => {
  const dir = fixture()
  const file = path.join(dir, '.planning/synthetic/app.exe')
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, '仅用于系统回收接口验收的合成文件')
  assert.match(run(`. ${literal(script)}
    $r=${literal(dir)}; $p=${literal(file)}
    Move-ProjectExeToRecycleBin $r $p (Get-FileHash -LiteralPath $p).Hash
    if(Test-Path -LiteralPath $p){throw '系统回收未完成'}
    '合成系统回收通过'`), /合成系统回收通过/)
})
