/** 合成资料页宿主；不连接后端、生产或模型。 */
const component = require('./modelManagement.cjs')
module.exports = function fixture(options = {}) {
  const calls = []
  let state = {
    tasks: options.existing ? [{ id: 'existing' }] : [],
    groups: [],
    assignments: {},
    groupOrder: {},
    currentTaskId: null,
  }
  const saved = new Map()
  const transfer = {
    id: 'synthetic',
    manifest_hash: 'hash',
    tasks: 1,
    images: 1,
    reading: 1,
    resume: [
      {
        task_id: 'a',
        generation: 2,
        reason: 'model_mapping_required',
        model_name: 'synthetic-model',
      },
    ],
  }
  const result = {
    id: transfer.id,
    manifest_hash: transfer.manifest_hash,
    state: {
      tasks: [
        {
          id: 'a',
          generation: 2,
          status: 'PAUSED',
          markdown: [{ ver_id: 'old', content: '旧成果' }],
        },
      ],
      currentTaskId: 'a',
      groups: [],
      assignments: {},
      groupOrder: {},
    },
    reading: [{ key: 'reading-a', value: { progress: 0.5 } }],
  }
  if (options.gaps) {
    transfer.available_images = 0
    transfer.image_gaps = [
      {
        path: '/static/screenshots/synthetic-missing.png',
        reason: 'source_not_found',
        owners: ['a'],
      },
    ]
    result.state.tasks[0].historyTransfer = {
      packageId: transfer.id,
      sourceStatus: 'PAUSED',
      resumeReason: 'model_mapping_required',
      imageGaps: transfer.image_gaps.map(({ path, reason }) => ({ path, reason })),
    }
  }
  const store = Object.assign(selector => selector(state), {
    getState: () => state,
    setState(value) {
      calls.push('set-history')
      state = value
    },
  })
  const model = {
    modelList: [
      { id: 'project-model', provider_id: 'project-provider', model_name: 'synthetic-model' },
    ],
    loadEnabledModels: async () => calls.push('local-models'),
  }
  global.localStorage = {
    getItem: key => saved.get(key) || null,
    setItem: (key, value) => saved.set(key, value),
  }
  global.window = { confirm: () => options.confirm !== false }
  const f = component('pages/SettingPage/ProjectData.tsx', {
    'react-router-dom': { Link: 'a' },
    '@/services/projectData': {
      listHistoryPackages: async () => {
        calls.push('inspect')
        return { packages: [transfer] }
      },
      activateHistoryPackage: async (value, confirmed) => {
        calls.push('activate')
        if (options.gaps && confirmed !== true) throw new Error('缺图未确认')
        return structuredClone(result)
      },
      confirmHistorySaved: async () => {
        calls.push('backend-ack')
      },
      bindHistoryModel: async (...args) => {
        calls.push(['bind', ...args])
      },
    },
    '@/store/taskStore': { useTaskStore: store },
    '@/store/taskStore/persistence': {
      flushTaskPersistence: async () => {
        calls.push('flush-history')
        if (options.failFlush) throw new Error('合成保存失败')
      },
    },
    '@/store/readingPosition': {
      readingPositions: { save: async () => calls.push('reading') },
      flushReadingPositions: async () => calls.push('flush-reading'),
    },
    '@/store/persistenceStatus': { assertPersistenceWritable() {} },
    '@/store/modelStore': { useModelStore: selector => selector(model) },
  })
  f.render()
  return {
    ...f,
    options,
    calls,
    state: () => state,
    nodes: () => component.nodes(f.tree()),
    text: () => component.text(f.tree()),
    async click(label) {
      const button = component
        .nodes(f.tree())
        .find(node => node.type === 'button' && component.text(node) === label)
      if (!button || button.props.disabled) throw new Error(`按钮不可用：${label}`)
      button.props.onClick()
      await f.flush()
    },
  }
}
