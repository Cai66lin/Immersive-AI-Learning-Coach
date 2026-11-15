/* 仅由用户在暂停收尾后的安装版控制台手动执行；完整历史，后台断点另行离线采集。 */
(async () => {
  'use strict'
  // 只输出固定分类，不把异常原文或用户资料写入控制台。
  let stage = '环境检查', httpStatus = 0
  class ExportStopped extends Error {
    constructor(category) { super('人工导出停止'); this.category = category }
  }
  const stop = category => { throw new ExportStopped(category) }
  let pageClosed = false, exportController
  const assertPageOpen = () => { if (pageClosed) stop('export_page_closed') }
  const onPageClosed = () => { pageClosed = true; exportController?.abort() }
  // 确认属于本脚本，不调用桌面原生对话框或改变其权限。
  const confirmExport = (tasks, positions, images) => new Promise((resolve, reject) => {
    let overlay, settled = false
    const previousFocus = document.activeElement
    const finish = (accepted, error) => {
      if (settled) return
      settled = true
      exportController.signal.removeEventListener('abort', onAbort)
      overlay?.removeEventListener('keydown', onKey)
      overlay?.remove()
      try { previousFocus?.focus?.() } catch { /* 原焦点不可用不影响停止和清理。 */ }
      if (error) reject(error)
      else resolve(accepted === true)
    }
    const onAbort = () => finish(false, new ExportStopped('export_page_closed'))
    let accept, cancel
    const onKey = event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); finish(false) }
      if (event.key === 'Tab') {
        event.preventDefault()
        ;(document.activeElement === cancel ? accept : cancel).focus()
      }
    }
    try {
      assertPageOpen()
      if (!document.body || document.getElementById('bilinote-history-export-confirmation'))
        stop('confirmation_unavailable')
      overlay = document.createElement('div')
      overlay.id = 'bilinote-history-export-confirmation'
      Object.assign(overlay.style, { position: 'fixed', inset: '0', zIndex: '2147483647',
        background: 'rgba(15,23,42,.45)', display: 'flex', alignItems: 'center',
        justifyContent: 'center', padding: '24px', boxSizing: 'border-box' })
      const panel = document.createElement('section')
      panel.setAttribute('role', 'dialog')
      panel.setAttribute('aria-modal', 'true')
      panel.setAttribute('aria-labelledby', overlay.id + '-title')
      Object.assign(panel.style, { background: '#fff', color: '#17212b', borderRadius: '16px',
        padding: '24px', maxWidth: '520px', width: '100%', maxHeight: '80vh', overflow: 'auto',
        boxShadow: '0 20px 70px rgba(0,0,0,.2)', font: '15px/1.7 system-ui,sans-serif' })
      const title = document.createElement('h2')
      title.id = overlay.id + '-title'
      title.textContent = '导出全部生成历史'
      Object.assign(title.style, { margin: '0 0 12px', fontSize: '21px', fontWeight: '600' })
      const counts = document.createElement('p')
      counts.textContent = `${tasks}条生成历史 · ${positions}条阅读位置 · ${images}张本地配图`
      const description = document.createElement('p')
      description.textContent = '导出全部历史、各版成果、阅读位置和本地配图。请先暂停任务并完成保存，下载后关闭安装版；缺失配图和后台断点将在离线采集时核对。'
      const actions = document.createElement('div')
      Object.assign(actions.style, { display: 'flex', justifyContent: 'flex-end', gap: '12px', marginTop: '20px' })
      cancel = document.createElement('button')
      accept = document.createElement('button')
      for (const button of [cancel, accept]) {
        button.type = 'button'
        Object.assign(button.style, { padding: '9px 16px', border: '1px solid #cbd5e1',
          borderRadius: '8px', cursor: 'pointer', font: 'inherit', background: '#fff', color: '#17212b' })
      }
      cancel.textContent = '取消'
      accept.textContent = '确认导出'
      Object.assign(accept.style, { background: '#286b56', color: '#fff', borderColor: '#286b56' })
      cancel.addEventListener('click', () => finish(false))
      accept.addEventListener('click', () => finish(true))
      actions.append(cancel, accept)
      panel.append(title, counts, description, actions)
      overlay.append(panel)
      overlay.addEventListener('keydown', onKey)
      exportController.signal.addEventListener('abort', onAbort, { once: true })
      document.body.append(overlay)
      cancel.focus()
    } catch (error) {
      finish(false, error instanceof ExportStopped ? error : new ExportStopped('confirmation_unavailable'))
    }
  })
  const storageCategory = error => error?.name === 'SecurityError' || error?.name === 'NotAllowedError'
    ? 'storage_access_denied' : 'storage_read_failed'
  const pick = (value, fields) => Object.fromEntries(fields.filter(key => value?.[key] !== undefined)
    .map(key => [key, structuredClone(value[key])]))
  const openReadOnly = async name => {
    if (typeof indexedDB.databases !== 'function') stop('database_list_unavailable')
    const databases = await indexedDB.databases()
    if (!databases.some(item => item.name === name)) return null
    return await new Promise((resolve, reject) => {
      const request = indexedDB.open(name)
      request.onupgradeneeded = () => { request.transaction.abort(); reject(new ExportStopped('database_version_changed')) }
      request.onerror = () => reject(new ExportStopped(storageCategory(request.error)))
      request.onsuccess = () => resolve(request.result)
    })
  }
  const read = async (db, store, all = false) => {
    if (!db || !db.objectStoreNames.contains(store)) return null
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction(store, 'readonly')
      const objectStore = transaction.objectStore(store)
      const request = all ? objectStore.openCursor() : objectStore.get('task-storage')
      const rows = []
      let result
      request.onerror = () => reject(new ExportStopped(storageCategory(request.error)))
      request.onsuccess = () => {
        if (!all) { result = request.result; return }
        const cursor = request.result
        if (cursor) { rows.push({ key: cursor.key, value: cursor.value }); cursor.continue() }
      }
      transaction.onabort = () => reject(new ExportStopped('transaction_aborted'))
      transaction.oncomplete = () => resolve(all ? rows : result)
    })
  }
  let history, reading
  try {
    exportController = new AbortController()
    globalThis.addEventListener('pagehide', onPageClosed)
    globalThis.addEventListener('beforeunload', onPageClosed)
    stage = '历史数据库'
    history = await openReadOnly('keyval-store')
    stage = '阅读位置数据库'
    reading = await openReadOnly('bilinote-reading-positions')
    stage = '历史读取'
    const text = await read(history, 'keyval')
    const exportedAt = new Date().toISOString()
    if (text == null) stop('history_missing')
    if (typeof text !== 'string') stop('history_format_invalid')
    stage = '历史解析'
    let saved
    try { saved = JSON.parse(text).state } catch { stop('invalid_history_json') }
    if (!Array.isArray(saved?.tasks)) stop('history_format_invalid')
    stage = '任务检查'
    if (saved.tasks.some(task => ['RUNNING', 'PAUSING', 'PARSING', 'DOWNLOADING', 'TRANSCRIBING', 'SUMMARIZING', 'SAVING'].includes(task.status)))
      stop('active_tasks_present')
    const ids = new Set(saved.tasks.map(task => task.id))
    if (ids.size !== saved.tasks.length) stop('duplicate_task')
    stage = '笔记白名单整理'
    const tasks = saved.tasks.map(task => {
      const value = pick(task, ['id', 'markdown', 'transcript', 'audioMeta', 'status', 'createdAt',
        'generation', 'resultRevision', 'completion', 'resultToken', 'message'])
      if (value.markdown == null && task.status !== 'SUCCESS') value.markdown = []
      if (typeof value.markdown !== 'string' && !Array.isArray(value.markdown)) stop('markdown_format_invalid')
      if (task.repair) value.repair = pick(task.repair, ['state', 'automatic_attempts', 'manual', 'message'])
      if (Array.isArray(value.markdown)) value.markdown = value.markdown.map(version => pick(version,
        ['generation', 'resultRevision', 'completion', 'ver_id', 'content', 'style', 'model_name', 'created_at']))
      value.formData = pick(task.formData, ['video_url', 'link', 'screenshot', 'platform', 'quality',
        'model_name', 'provider_id', 'style', 'format', 'extras', 'video_understanding', 'video_interval', 'grid_size'])
      value.transcript = pick(task.transcript, ['full_text', 'language', 'segments'])
      value.audioMeta = pick(task.audioMeta, ['cover_url', 'duration', 'platform', 'title', 'video_id'])
      value.audioMeta.raw_info = pick(task.audioMeta?.raw_info, ['title', 'uploader', 'description', 'tags',
        'webpage_url', 'view_count', 'like_count', 'comment_count'])
      return value
    })
    stage = '阅读位置读取'
    const readingRows = await read(reading, 'positions', true) || []
    const positions = readingRows.filter(row => {
      if (typeof row.key !== 'string') return false
      try { return ids.has(JSON.parse(row.key)[0]) } catch { return false }
    })
    stage = '分组排序整理'
    const assignments = Object.fromEntries(Object.entries(saved.assignments || {}).filter(([id]) => ids.has(id)))
    const groupOrder = Object.fromEntries(Object.entries(saved.groupOrder || {}).map(([group, order]) =>
      [group, Array.isArray(order) ? order.filter(id => ids.has(id)) : order]))
    stage = '配图扫描'
    const images = [], pendingImages = [], paths = new Set()
    const scan = value => {
      if (typeof value === 'string') {
        for (const match of value.matchAll(/(?:https?:\/\/[^\s<>"'()\[\]]+)?\/static\/screenshots\/[^\s<>"'()\[\]]+/gi)) {
          const raw = match[0]
          if (/^https?:/i.test(raw) && !/^https?:\/\/(?:localhost|127\.0\.0\.1)(?::\d+)?\//i.test(raw)) continue
          const localPort = raw.match(/^https?:\/\/(?:localhost|127\.0\.0\.1):(\d+)\//i)?.[1]
          if (localPort && localPort !== '8483') stop('image_source_not_supported')
          let path
          try { path = decodeURIComponent(raw.replace(/^https?:\/\/[^/]+/i, '').split(/[?#]/)[0]) }
          catch { stop('image_path_denied') }
          if (!/^\/static\/screenshots\/[\p{L}\p{N}_./-]+\.(png|jpe?g|gif|webp)$/iu.test(path) || path.split('/').includes('..'))
            stop('image_path_denied')
          paths.add(path)
        }
      } else if (Array.isArray(value)) value.forEach(scan)
      else if (value && typeof value === 'object') Object.values(value).forEach(scan)
    }
    tasks.forEach(scan)
    stage = '人工确认'
    if (await confirmExport(tasks.length, positions.length, paths.size) !== true)
      return console.info('已取消，未导出或修改数据。')
    for (const path of paths) {
      assertPageOpen()
      stage = '配图读取'
      httpStatus = 0
      if (path.split('/').includes('..')) stop('image_path_denied')
      let response
      try { response = await fetch('http://127.0.0.1:8483' + path,
        { cache: 'no-store', credentials: 'omit', signal: exportController.signal }) }
      catch { assertPageOpen(); stop('image_request_failed') }
      assertPageOpen()
      httpStatus = Number.isInteger(response.status) && response.status >= 100 && response.status <= 599 ? response.status : 0
      if (httpStatus === 404) {
        pendingImages.push({ path, reason: 'http_404' })
        continue
      }
      if (!response.ok) stop('image_http_failed')
      const bytes = new Uint8Array(await response.arrayBuffer())
      assertPageOpen()
      stage = '配图摘要'
      const sha256 = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), byte => byte.toString(16).padStart(2, '0')).join('')
      assertPageOpen()
      let binary = ''
      for (let start = 0; start < bytes.length; start += 32768)
        binary += String.fromCharCode(...bytes.subarray(start, start + 32768))
      images.push({ path, sha256, base64: btoa(binary) })
    }
    stage = '快照序列化'
    if (await read(history, 'keyval') !== text || JSON.stringify(await read(reading, 'positions', true) || []) !== JSON.stringify(readingRows))
      stop('history_changed_during_export')
    assertPageOpen()
    const snapshot = { format: 'bilinote-project-history-v3', exported_at: exportedAt,
      state: { tasks, currentTaskId: ids.has(saved.currentTaskId) ? saved.currentTaskId : null,
        groups: structuredClone(saved.groups || []), assignments, groupOrder }, reading: positions, images,
      pending_images: pendingImages }
    const blob = new Blob([JSON.stringify(snapshot)], { type: 'application/json' })
    stage = '本机下载'
    const url = URL.createObjectURL(blob), link = document.createElement('a')
    link.href = url
    link.download = 'bilinote-project-snapshot-' + new Date().toISOString().replace(/[:.]/g, '-') + '.json'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 60000)
    console.info(JSON.stringify({ 已生成本机下载: true, 历史: tasks.length, 阅读位置: positions.length, 配图: images.length,
      配图待离线核对: pendingImages.length,
      状态数量: tasks.reduce((counts, task) => ({ ...counts, [task.status]: (counts[task.status] || 0) + 1 }), {}),
      边界: '原存储未修改；断点尚未采集。只提供本机文件路径，不发送正文。' }))
  } catch (error) {
    const category = error instanceof ExportStopped ? error.category
      : error?.name === 'SecurityError' || error?.name === 'NotAllowedError' ? 'storage_access_denied' : 'unexpected_failure'
    console.error('人工导出停止，未修改原存储。请确认已暂停且本地历史及配图可读取；不要发送原文或密钥。')
    console.info(JSON.stringify({ 导出停止: true, 阶段: stage, 类别: category, HTTP状态: httpStatus }))
  } finally {
    globalThis.removeEventListener?.('pagehide', onPageClosed)
    globalThis.removeEventListener?.('beforeunload', onPageClosed)
    history?.close()
    reading?.close()
  }
})()
