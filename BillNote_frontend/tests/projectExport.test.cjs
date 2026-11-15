const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const { webcrypto } = require('node:crypto')

const source = readFileSync(path.join(__dirname, '../../tools/project-data-export.js'), 'utf8')
const privateText = '合成私有名称和正文，绝不能出现在诊断日志中'
const sample = () => ({ state: {
  tasks: [{ id: 'synthetic-note', status: 'SUCCESS', markdown: '# 合成笔记',
    formData: { model_name: '合成模型', api_key: privateText },
    audioMeta: { title: privateText }, transcript: { full_text: privateText } }],
  groups: [], assignments: {}, groupOrder: {}, currentTaskId: 'synthetic-note',
} })

async function runExport(options = {}) {
  const state = options.state || sample()
  const raw = options.raw === undefined ? JSON.stringify(state) : options.raw
  const result = { logs: [], opens: [], modes: [], fetches: 0, downloads: 0, confirms: 0, closes: 0, nativeConfirms: 0, removed: 0 }
  const names = options.names || ['keyval-store', 'bilinote-reading-positions']
  const rows = options.reading || [{ key: '["synthetic-note","markdown",""]', value: { schema: 1, progress: .5 } }]
  const database = name => ({
    objectStoreNames: { contains: () => true },
    close() { result.closes++ },
    transaction(store, mode) {
      result.modes.push(mode)
      const transaction = { objectStore() { return {
        get(key) {
          assert.equal(key, 'task-storage')
          const request = {}
          queueMicrotask(() => {
            request.result = raw
            request.onsuccess()
            queueMicrotask(() => transaction.oncomplete())
          })
          return request
        },
        openCursor() {
          assert.equal(name, 'bilinote-reading-positions')
          const request = {}
          let index = 0
          const next = () => queueMicrotask(() => {
            request.result = index < rows.length ? { ...rows[index++], continue: next } : null
            request.onsuccess()
            if (!request.result) queueMicrotask(() => transaction.oncomplete())
          })
          next()
          return request
        },
      } } }
      return transaction
    },
  })
  const indexedDB = {
    databases: options.noDatabaseList ? undefined : async () => names.map(name => ({ name })),
    open(name) {
      result.opens.push(name)
      const request = {}
      queueMicrotask(() => {
        if (options.denyDatabase === name) {
          request.error = { name: 'SecurityError', message: privateText }
          request.onerror()
        } else {
          request.result = database(name)
          request.onsuccess()
        }
      })
      return request
    },
  }
  const pageEvents = new EventTarget()
  const pageListeners = new Set()
  const closePage = () => pageEvents.dispatchEvent(new Event('pagehide'))
  const descendants = element => [element, ...element.children.flatMap(descendants)]
  class PageElement extends EventTarget {
    constructor(tag) {
      super()
      this.tagName = tag.toUpperCase()
      this.children = []
      this.style = {}
      this.attributes = {}
      this.parentNode = null
      this.textContent = ''
    }
    setAttribute(name, value) { this.attributes[name] = value }
    append(...children) {
      if (options.domFailure && this.tagName === 'BODY') throw new Error(privateText)
      for (const child of children) {
        child.parentNode = this
        this.children.push(child)
        if (this.tagName !== 'BODY' || child.id !== 'bilinote-history-export-confirmation') continue
        result.confirms++
        result.confirmationText = descendants(child).map(node => node.textContent).join('\n')
        result.dialog = descendants(child).find(node => node.attributes.role === 'dialog')
        const buttons = descendants(child).filter(node => node.tagName === 'BUTTON')
        const accept = buttons.find(node => node.textContent === '确认导出')
        const cancel = buttons.find(node => node.textContent === '取消')
        queueMicrotask(async () => {
          try {
            if (options.onConfirmation) await options.onConfirmation({ result, root: child, accept, cancel, closePage })
            else (options.confirm === false ? cancel : accept).click()
          } catch (error) { result.interactionError = error; cancel?.click() }
        })
      }
    }
    remove() {
      if (!this.parentNode) return
      this.parentNode.children = this.parentNode.children.filter(child => child !== this)
      this.parentNode = null
      result.removed++
    }
    focus() { document.activeElement = this }
    click() {
      if (this.tagName === 'A') result.downloads++
      else this.dispatchEvent(new Event('click'))
    }
  }
  const document = {
    createElement: tag => new PageElement(tag),
    getElementById: id => descendants(document.body).find(element => element.id === id) || null,
    activeElement: null,
  }
  document.body = options.noBody ? null : new PageElement('body')
  document.activeElement = new PageElement('button')
  const originalFocus = document.activeElement
  await vm.runInNewContext(source, {
    indexedDB, structuredClone, Blob, Uint8Array, crypto: webcrypto, AbortController,
    addEventListener(name, handler) { pageListeners.add(handler); pageEvents.addEventListener(name, handler) },
    removeEventListener(name, handler) { pageListeners.delete(handler); pageEvents.removeEventListener(name, handler) },
    console: Object.fromEntries(['info', 'error'].map(kind => [kind, (...args) => result.logs.push(args.map(String).join(' '))])),
    confirm() { result.nativeConfirms++; throw new Error('原生确认接口不得被调用') },
    fetch: async (url, request) => {
      result.fetches++
      if (options.onFetch) await options.onFetch({ closePage, request })
      if (options.networkError) throw new Error(privateText)
      const status = options.imageStatuses?.[url] || options.imageStatus || 200
      return { ok: status === 200, status,
        arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer }
    },
    btoa: value => Buffer.from(value, 'binary').toString('base64'),
    URL: { createObjectURL(blob) { result.blob = blob; return 'blob:synthetic' }, revokeObjectURL() {} },
    document,
    setTimeout() {},
  })
  if (result.interactionError) throw result.interactionError
  result.diagnostic = result.logs.map(line => {
    try { return JSON.parse(line) } catch { return null }
  }).find(value => value?.导出停止)
  assert.ok(result.modes.every(mode => mode === 'readonly'))
  assert.ok(!result.logs.join('\n').includes(privateText))
  assert.equal(pageListeners.size, 0)
  if (result.confirms) assert.equal(document.activeElement, originalFocus)
  assert.equal(document.body?.children.length || 0, 0)
  return result
}

test('正常导出保持完整正文与白名单，只读原存储且日志不泄露私有文本', async () => {
  const result = await runExport()
  assert.equal(result.downloads, 1)
  const snapshot = JSON.parse(await result.blob.text())
  assert.equal(snapshot.state.tasks[0].transcript.full_text, privateText)
  assert.equal(snapshot.state.tasks[0].formData.api_key, undefined)
  assert.equal(snapshot.reading.length, 1)
  assert.equal(result.fetches, 0)
  assert.equal(result.diagnostic, undefined)
})

test('历史数据库缺失指出固定阶段类别，不创建缺失数据库', async () => {
  const result = await runExport({ names: ['bilinote-reading-positions'] })
  assert.equal(result.downloads, 0)
  assert.equal(result.diagnostic?.阶段, '历史读取')
  assert.equal(result.diagnostic?.类别, 'history_missing')
  assert.ok(!result.opens.includes('keyval-store'))
})

test('数据库列表API不可用和存储访问被拒分别分类', async () => {
  const unavailable = await runExport({ noDatabaseList: true })
  assert.equal(unavailable.diagnostic?.类别, 'database_list_unavailable')
  const denied = await runExport({ denyDatabase: 'keyval-store' })
  assert.equal(denied.diagnostic?.阶段, '历史数据库')
  assert.equal(denied.diagnostic?.类别, 'storage_access_denied')
  assert.equal(denied.downloads, 0)
})

test('历史JSON错误只输出固定类别，不输出原值或解析异常', async () => {
  const result = await runExport({ raw: privateText })
  assert.equal(result.diagnostic?.阶段, '历史解析')
  assert.equal(result.diagnostic?.类别, 'invalid_history_json')
  assert.equal(result.confirms, 0)
})

test('实际活动阶段仍阻止完整导出', async () => {
  const state = sample()
  state.state.tasks.push({ id: 'synthetic-active', status: 'RUNNING' })
  const result = await runExport({ state })
  assert.equal(result.diagnostic?.阶段, '任务检查')
  assert.equal(result.diagnostic?.类别, 'active_tasks_present')
  assert.equal(result.downloads, 0)
  assert.equal(result.fetches, 0)
})

test('全部未完成记录和已有版本随完整历史保留，不改成功状态', async () => {
  const state = sample()
  for (const status of ['PENDING', 'PAUSED', 'INTERRUPTED', 'FAILED'])
    state.state.tasks.push({ id: `synthetic-${status}`, status, markdown: [{ ver_id: 'old', content: '# 旧成果' }], formData: {} })
  const result = await runExport({ state })
  const snapshot = JSON.parse(await result.blob.text())
  assert.equal(snapshot.format, 'bilinote-project-history-v3')
  assert.equal(snapshot.state.tasks.length, 5)
  assert.equal(snapshot.state.tasks[1].status, 'PENDING')
  assert.equal(snapshot.state.tasks[1].markdown[0].content, '# 旧成果')
  assert.equal(result.fetches, 0)
})

test('配图HTTP失败与网络失败区分且不导出不完整快照、不重试', async () => {
  for (const failure of [{ imageStatus: 403 }, { imageStatus: 500 }, { networkError: true }]) {
    const state = sample()
    state.state.tasks[0].markdown += '\n![](/static/screenshots/synthetic.png)'
    const result = await runExport({ state, ...failure })
    assert.equal(result.diagnostic?.阶段, '配图读取')
    assert.equal(result.diagnostic?.类别, failure.imageStatus ? 'image_http_failed' : 'image_request_failed')
    assert.equal(result.diagnostic?.HTTP状态, failure.imageStatus || 0)
    assert.equal(result.fetches, 1)
    assert.equal(result.downloads, 0)
  }
})

test('404只登记待核对并继续后续图片，不删除引用、不重试或声称源缺图', async () => {
  const state = sample()
  state.state.tasks[0].markdown += '\n![](/static/screenshots/missing.png)\n![](/static/screenshots/found.png)'
  const result = await runExport({ state, imageStatuses: { 'http://127.0.0.1:8483/static/screenshots/missing.png': 404 } })
  assert.equal(result.fetches, 2)
  assert.equal(result.downloads, 1)
  assert.equal(result.diagnostic, undefined)
  const snapshot = JSON.parse(await result.blob.text())
  assert.deepEqual(snapshot.pending_images, [{ path: '/static/screenshots/missing.png', reason: 'http_404' }])
  assert.equal(snapshot.images.length, 1)
  assert.equal(snapshot.state.tasks[0].markdown, state.state.tasks[0].markdown)
  assert.ok(!result.logs.join('').includes('/static/screenshots'))
})

test('未预期字段错误仍只输出固定阶段，不转储异常或丢弃问题数据继续', async () => {
  const state = sample()
  state.state.tasks[0].markdown = null
  const result = await runExport({ state })
  assert.equal(result.diagnostic?.阶段, '笔记白名单整理')
  assert.equal(result.diagnostic?.类别, 'markdown_format_invalid')
  assert.equal(result.downloads, 0)
})

test('无阅读数据库及用户取消保持原行为，不创建存储或继续下载', async () => {
  const missing = await runExport({ names: ['keyval-store'] })
  assert.equal(JSON.parse(await missing.blob.text()).reading.length, 0)
  assert.deepEqual(missing.opens, ['keyval-store'])
  const cancelled = await runExport({ confirm: false })
  assert.equal(cancelled.downloads, 0)
  assert.equal(cancelled.diagnostic, undefined)
  assert.equal(cancelled.fetches, 0)
})

test('页内确认真正等待点击，确认前不读取图片或下载，也不调用原生dialog', async () => {
  const state = sample()
  state.state.tasks[0].markdown += '\n![](/static/screenshots/synthetic.png)'
  const result = await runExport({ state, onConfirmation: async ({ result, accept }) => {
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(result.fetches, 0)
    assert.equal(result.downloads, 0)
    assert.equal(result.nativeConfirms, 0)
    assert.equal(result.dialog.attributes['aria-modal'], 'true')
    assert.ok(result.confirmationText.includes('1条生成历史'))
    assert.ok(!result.confirmationText.includes(privateText))
    accept.click()
    accept.click()
  } })
  assert.equal(result.confirms, 1)
  assert.equal(result.nativeConfirms, 0)
  assert.equal(result.fetches, 1)
  assert.equal(result.downloads, 1)
  assert.equal(result.removed, 1)
})

test('页内确认点击取消和Esc均不读取图片或下载', async () => {
  for (const escape of [false, true]) {
    const state = sample()
    state.state.tasks[0].markdown += '\n![](/static/screenshots/synthetic.png)'
    const result = await runExport({ state, onConfirmation: ({ root, cancel }) => {
      if (!escape) return cancel.click()
      const event = new Event('keydown', { cancelable: true })
      event.key = 'Escape'
      root.dispatchEvent(event)
    } })
    assert.equal(result.confirms, 1)
    assert.equal(result.nativeConfirms, 0)
    assert.equal(result.fetches, 0)
    assert.equal(result.downloads, 0)
    assert.equal(result.diagnostic, undefined)
  }
})

test('页内确认不可创建或挂载失败时固定分类停止，不泄露异常原文', async () => {
  for (const failure of [{ noBody: true }, { domFailure: true }]) {
    const result = await runExport(failure)
    assert.equal(result.diagnostic?.阶段, '人工确认')
    assert.equal(result.diagnostic?.类别, 'confirmation_unavailable')
    assert.equal(result.fetches, 0)
    assert.equal(result.downloads, 0)
    assert.equal(result.nativeConfirms, 0)
  }
})

test('页内确认期间页面关闭即停止，不读取图片或下载', async () => {
  const result = await runExport({ onConfirmation: ({ closePage }) => closePage() })
  assert.equal(result.diagnostic?.阶段, '人工确认')
  assert.equal(result.diagnostic?.类别, 'export_page_closed')
  assert.equal(result.fetches, 0)
  assert.equal(result.downloads, 0)
  assert.equal(result.nativeConfirms, 0)
})

test('确认后读取图片期间页面关闭同样中止，不输出不完整下载', async () => {
  const state = sample()
  state.state.tasks[0].markdown += '\n![](/static/screenshots/synthetic.png)'
  const result = await runExport({ state, onFetch: ({ closePage, request }) => {
    closePage()
    assert.equal(request.signal.aborted, true)
  } })
  assert.equal(result.diagnostic?.类别, 'export_page_closed')
  assert.equal(result.fetches, 1)
  assert.equal(result.downloads, 0)
  assert.equal(result.nativeConfirms, 0)
})
