const assert = require('node:assert/strict')
const test = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const root = path.join(__dirname, '../src-tauri/src')

test('正式获准退出入口先核验状态，再清理持有句柄，最后请求退出', () => {
  const source = fs.readFileSync(path.join(root, 'lib.rs'), 'utf8')
  const body = source.match(/pub\(crate\) fn finish_accepted_exit\([^]*?\n\}/)?.[0]
  assert.ok(body, '正式源码应包含共用的获准退出入口')
  assert.ok(body.indexOf('desktop_close::can_exit') < body.indexOf('kill_backend_sidecar'))
  assert.ok(body.indexOf('kill_backend_sidecar') < body.indexOf('app_handle.exit(0)'))
  assert.match(source, /RunEvent::Exit\s*=>\s*\{\s*kill_backend_sidecar/)
  assert.match(source, /child\.kill\(\)\.is_err\(\)/)
})

test('正常保存和原生明确放弃均走共用入口，不保留绕开清理的直接退出', () => {
  const source = fs.readFileSync(path.join(root, 'desktop_close.rs'), 'utf8')
  assert.match(source, /if changed \{ crate::finish_accepted_exit\(&handle\); \}/)
  assert.match(source, /if accepted \{ crate::finish_accepted_exit\(&app\); \}/)
  assert.doesNotMatch(source, /(?:app|handle)\.exit\(0\)/)
  assert.match(source, /value\.prepared/)
  assert.match(source, /current_session/)
  const finish = source.match(/pub fn desktop_finish_close\([^]*?\n\}/)?.[0]
  assert.ok(finish.includes('if !discard { desktop_ready_rpc'))
  assert.doesNotMatch(finish, /#\[cfg/)
  const ready = source.slice(source.indexOf('fn desktop_ready_rpc'))
  assert.match(ready, /crate::backend_port\(\)/)
  assert.match(ready, /close-ready/)
})
