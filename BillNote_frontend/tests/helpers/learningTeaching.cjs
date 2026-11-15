/** 教学闭环组件复用既有钩子宿主，仅注入合成服务。 */
// 作为--require入口时，主进程与测试子进程均保持真实资料和业务网络阻断。
if (!globalThis[Symbol.for('bilinote.learning.synthetic.guard')]) {
  globalThis[Symbol.for('bilinote.learning.synthetic.guard')] = true
  const fs = require('node:fs'), path = require('node:path')
  const denied = () => { throw new Error('合成前端验证禁止业务网络') }
  require('node:net').Socket.prototype.connect = denied
  require('node:dns').lookup = denied
  require('node:dns').promises.lookup = denied
  require('node:http').request = require('node:http').get = denied
  require('node:https').request = require('node:https').get = denied
  globalThis.fetch = denied
  const check = value => {
    if (typeof value !== 'string' && !Buffer.isBuffer(value) && !(value instanceof URL)) return
    const name = path.resolve(value instanceof URL ? require('node:url').fileURLToPath(value) : String(value))
      .replaceAll('\\', '/').toLowerCase()
    if (name.split('/').includes('.local-data') || /(?:^|\/)\.env(?:$|\.)|\.dpapi$/.test(name) ||
        name.includes('/software/bilinotelearningagent/models/') || /\.(?:db|sqlite3?|pckl|onnx)$/.test(name))
      throw new Error('合成前端验证禁止真实资料或密钥')
  }
  for (const name of ['readFileSync', 'readFile', 'openSync', 'open', 'createReadStream']) {
    const original = fs[name]
    fs[name] = function (file, ...args) { check(file); return original.call(this, file, ...args) }
  }
  for (const name of ['readFile', 'open']) {
    const original = fs.promises[name]
    fs.promises[name] = function (file, ...args) { check(file); return original.call(this, file, ...args) }
  }
}
const fixture = require('./modelManagement.cjs')
module.exports = fixture
module.exports.nodes = fixture.nodes
module.exports.text = fixture.text
module.exports.deferred = () => {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
module.exports.button = (view, name) => fixture.nodes(view.tree()).find(row =>
  row.type === 'button' && fixture.text(row).includes(name))
