const assert = require('node:assert/strict')
const test = require('node:test')
const makeLoader = require('./helpers/loadTypescript.cjs')

/** 用可控时间与最小 DOM 验证手势边界，不访问真实任务或浏览器存储。 */
function harness() {
  const saved = new Map()
  const timers = new Map()
  const frames = new Map()
  let clock = 0
  let token = 0
  let cleanup
  let target = null
  let visual = null
  let capture = null
  const selections = []
  const drops = []
  const expands = []
  class Element extends EventTarget {
    constructor(dataset = {}, rect = { left: 0, right: 400, top: 0, bottom: 400 }) {
      super()
      this.dataset = dataset
      this.rect = rect
    }
    closest(selector) {
      if (selector.includes('data-drag-handle')) return this.dataset.dragHandle ? this : null
      if (selector.includes('data-history-card')) return this.dataset.historyCard ? this : null
      if (selector.includes('data-drop-group')) return this.dataset.dropGroup ? this : null
      if (selector.includes('data-radix')) return viewport
      return null
    }
    getBoundingClientRect() {
      return this.rect
    }
  }
  const viewport = new Element()
  viewport.scrollTop = 0
  const root = new Element()
  const cards = [
    new Element({ historyCard: 'a', groupId: 'g' }, { left: 20, right: 380, top: 60, bottom: 110 }),
    new Element(
      { historyCard: 'b', groupId: 'g' },
      { left: 20, right: 380, top: 120, bottom: 170 }
    ),
  ]
  const header = new Element({ dropGroup: 'h' }, { left: 0, right: 400, top: 190, bottom: 220 })
  const handle = new Element({ dragHandle: 'a' })
  root.contains = element => [root, ...cards, header, handle].includes(element)
  root.querySelectorAll = () => cards
  root.setPointerCapture = id => {
    capture = id
  }
  root.hasPointerCapture = id => capture === id
  root.releasePointerCapture = () => {
    capture = null
  }
  const window = new EventTarget()
  function replace(name, value) {
    saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  replace('Element', Element)
  replace('window', window)
  replace('document', { body: { style: { userSelect: 'text' } }, elementFromPoint: () => target })
  replace('setTimeout', (fn, delay) => {
    timers.set(++token, { fn, at: clock + delay })
    return token
  })
  replace('clearTimeout', id => timers.delete(id))
  replace('requestAnimationFrame', fn => {
    frames.set(++token, fn)
    return token
  })
  replace('cancelAnimationFrame', id => frames.delete(id))
  const options = {
    enabled: true,
    groups: [{ id: 'g', members: ['a', 'b', 'hidden'].map(id => ({ task: { id } })) }],
    selectedIds: new Set(['hidden']),
    collapsed: new Set(['h']),
    onSelection: ids => selections.push(ids),
    onExpand: id => expands.push(id),
    onDrop: (ids, position) => drops.push({ ids, position }),
  }
  let refIndex = 0
  const load = makeLoader({
    react: {
      useRef: value => ({ current: refIndex++ === 0 ? root : value }),
      useState: () => [
        null,
        value => {
          visual = value
        },
      ],
      useEffect: fn => {
        cleanup = fn()
      },
    },
  })
  const hook = load('pages/HomePage/hooks/useHistoryGestures.ts').useHistoryGestures(options)
  function send(receiver, type, values = {}) {
    const event = new Event(type, { cancelable: true })
    for (const [key, value] of Object.entries({
      pointerId: 1,
      isPrimary: true,
      button: 0,
      clientX: 30,
      clientY: 70,
      ctrlKey: false,
      target: cards[0],
      ...values,
    })) {
      Object.defineProperty(event, key, { value })
    }
    receiver.dispatchEvent(event)
  }
  return {
    options,
    root,
    window,
    cards,
    header,
    handle,
    selections,
    drops,
    expands,
    hook,
    viewport,
    get visual() {
      return visual
    },
    get capture() {
      return capture
    },
    target(value) {
      target = value
    },
    send,
    advance(amount) {
      clock += amount
      for (const [id, item] of [...timers])
        if (item.at <= clock) {
          timers.delete(id)
          item.fn()
        }
    },
    frame(time) {
      const batch = [...frames.values()]
      frames.clear()
      batch.forEach(fn => fn(time))
    },
    close() {
      cleanup()
      assert.equal(timers.size, 0)
      assert.equal(frames.size, 0)
      assert.equal(document.body.style.userSelect, 'text')
      for (const [name, descriptor] of saved) {
        if (descriptor) Object.defineProperty(globalThis, name, descriptor)
        else delete globalThis[name]
      }
    },
  }
}

test('短点击不捕获指针；长按成立前移动取消，不改变选择', () => {
  const h = harness()
  try {
    h.send(h.root, 'pointerdown')
    assert.equal(h.capture, null)
    h.send(h.window, 'pointerup')
    h.advance(400)
    assert.equal(h.visual, null)
    assert.equal(h.selections.length, 0)
    h.send(h.root, 'pointerdown')
    h.send(h.window, 'pointermove', { clientX: 60 })
    h.advance(400)
    assert.equal(h.visual, null)
  } finally {
    h.close()
  }
})

test('300ms 长按框选、Ctrl 保留隐藏选择，Esc 恢复快照并释放资源', () => {
  const h = harness()
  try {
    h.send(h.root, 'pointerdown', { ctrlKey: true })
    h.advance(299)
    assert.equal(h.visual, null)
    h.advance(1)
    assert.equal(h.visual.kind, 'box')
    h.send(h.window, 'pointermove', { clientX: 150, clientY: 160 })
    assert.deepEqual(h.selections.at(-1), ['hidden', 'a', 'b'])
    h.send(h.window, 'keydown', { key: 'Escape' })
    assert.deepEqual(h.selections.at(-1), ['hidden'])
    assert.equal(h.visual, null)
    assert.equal(h.capture, null)
  } finally {
    h.close()
  }
})

test('普通框选替换选择，松开保留结果并抑制长按后的点击', () => {
  const h = harness()
  try {
    h.send(h.root, 'pointerdown')
    h.advance(300)
    h.send(h.window, 'pointermove', { clientY: 160 })
    h.send(h.window, 'pointerup', { clientY: 160 })
    assert.deepEqual(h.selections.at(-1), ['a', 'b'])
    const click = {
      prevented: false,
      stopped: false,
      preventDefault() {
        this.prevented = true
      },
      stopPropagation() {
        this.stopped = true
      },
    }
    h.hook.onClickCapture(click)
    assert.equal(click.prevented && click.stopped, true)
  } finally {
    h.close()
  }
})

test('多选手柄含隐藏项；悬停展开、边缘滚动，有效放置只提交一次', () => {
  const h = harness()
  try {
    h.options.selectedIds = new Set(['a', 'hidden'])
    h.target(h.header)
    h.send(h.root, 'pointerdown', { target: h.handle })
    h.send(h.window, 'pointermove', { clientY: 200 })
    assert.deepEqual(h.visual.ids, ['a', 'hidden'])
    assert.equal(h.visual.hiddenCount, 1)
    h.advance(500)
    assert.deepEqual(h.expands, ['h'])
    h.send(h.window, 'pointermove', { clientY: 390 })
    h.frame(16)
    assert.ok(h.viewport.scrollTop > 0)
    h.send(h.window, 'pointerup', { clientY: 200 })
    assert.deepEqual(h.drops, [{ ids: ['a', 'hidden'], position: { groupId: 'h' } }])
    assert.equal(h.visual, null)
  } finally {
    h.close()
  }
})

test('拖动到自身、列表外、失焦或指针取消，不提交且恢复原选择', () => {
  for (const reason of ['self', 'outside', 'blur', 'pointercancel']) {
    const h = harness()
    try {
      h.send(h.root, 'pointerdown', { target: h.handle })
      h.target(reason === 'self' ? h.cards[0] : h.header)
      h.send(h.window, 'pointermove', { clientY: 200 })
      if (reason === 'blur' || reason === 'pointercancel') h.send(h.window, reason)
      else h.send(h.window, 'pointerup', { clientX: reason === 'outside' ? 500 : 30, clientY: 200 })
      assert.deepEqual(h.drops, [])
      assert.deepEqual(h.selections.at(-1), ['hidden'])
      assert.equal(h.visual, null)
    } finally {
      h.close()
    }
  }
})
