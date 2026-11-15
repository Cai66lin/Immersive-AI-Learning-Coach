import fs from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'
import { fileURLToPath } from 'node:url'
import {
  readStable,
  strictInspect,
} from '../../../.planning/startup-result-token-ab-20261014/audit_backend_input.mjs'
import {
  validateTeachingMaterial,
  validateTeachingBackendResult,
} from '../../../.planning/startup-result-token-ab-20261014/teaching_input.mjs'
import { makeVariant } from '../../../.planning/startup-result-token-ab-20261014/abba_input.mjs'
import {
  inspectHistory,
  jsonEquivalent,
  historyProjection,
} from '../../../.planning/startup-sync-batching-20261016/diagnostic/final_state_oracle.mjs'

const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')
const plan = path.join(project, '.planning/startup-sync-batching-20261016')
export const copyRoot = path.join(plan, 'direct-production-copy-001')
const old = path.join(project, '.planning/startup-result-token-ab-20261014/private-input')
const digest = bytes => crypto.createHash('sha256').update(bytes).digest('hex')
const fail = () => {
  throw new Error('冻结副本或回放契约核验未通过，未输出私有内容')
}
const pins = {
  frontend: 'c3c33f7f6769dd5a45c984e76bf7167f5cb38b43846511659637f821f8dce03a',
  manifest: '118074e85799ba324050e949cc7c1b311683aed4195f0f18c0ffbbb66a28ef24',
  queue: '89116965f03dce594617913c189ad1d8ea38fc43e86cdbe6982446c1c561bb6c',
}

/** 仅移除目标自己的标记，所有正文、版本和布局原样保留。 */
export function makeReplaySeed(baseline, targetIds) {
  const seed = structuredClone(baseline)
  const targets = new Set(targetIds)
  if (targets.size !== targetIds.length || targets.size === 0) fail()
  let changed = 0
  for (const task of seed.tasks)
    if (targets.has(task.id)) {
      if (task.status !== 'SUCCESS' || !Object.hasOwn(task, 'resultToken')) fail()
      delete task.resultToken
      changed++
    }
  if (changed !== targets.size) fail()
  return seed
}

/** 只从已冻结的公开状态与结果派生响应，不运行队列或生成器。 */
export function assembleReplay(baseline, records, queueRows = []) {
  const snapshots = baseline.tasks.map(task => ({
    task_id: task.id,
    generation: task.generation ?? 0,
    status: task.status,
    message: task.message ?? '',
    queue: task.queue ?? null,
    result_token: task.resultToken ?? null,
  }))
  const results = Object.create(null)
  const targets = []
  const seen = new Set()
  for (const { id, result, status, token } of records) {
    if (seen.has(id) || !/^\d+:\d+$/.test(token)) fail()
    seen.add(id)
    const task = baseline.tasks.find(item => item.id === id)
    const snapshot = snapshots.find(item => item.task_id === id)
    if (!task || task.status !== 'SUCCESS' || typeof result.markdown !== 'string') fail()
    const generation = result.generation ?? 0
    const revision = result.result_revision ?? 1
    const row = queueRows.find(item => item.id === id)
    if (
      row &&
      (row.cancelled ||
        row.state !== 'succeeded' ||
        row.generation !== generation ||
        task.queue?.generation !== generation ||
        task.queue?.state !== 'succeeded')
    )
      fail()
    if (status.status && status.status !== 'SUCCESS') fail()
    if (
      !Number.isSafeInteger(generation) ||
      generation < 0 ||
      !Number.isSafeInteger(revision) ||
      revision < 1
    )
      fail()
    const completion = result.completion ?? null
    Object.assign(snapshot, { generation, message: status.message ?? '', result_token: token })
    results[id] = {
      task_id: id,
      status: 'SUCCESS',
      message: snapshot.message,
      generation,
      result_revision: revision,
      completion,
      queue: snapshot.queue,
      repair: snapshot.queue?.repair ?? null,
      result,
    }
    targets.push({ id, status: 'SUCCESS', token, generation, revision, completion, result })
  }
  if (targets.length !== baseline.tasks.filter(task => task.status === 'SUCCESS').length) fail()
  return { snapshots, results, targets }
}

/** 新副本只保存历史域与对应结果；禁止读取当前安装目录。 */
export function prepareProductionReplay() {
  // 目录由本次补丁独占建立，仅允许预先创建的忽略规则。
  if (fs.realpathSync(copyRoot) !== copyRoot || fs.readdirSync(copyRoot).join(',') !== '.gitignore')
    fail()
  const source = readStable(old, 'frontend-snapshot.md', 256 * 1024 * 1024)
  const manifestFile = readStable(old, 'backend-manifest.json', 8 * 1024 * 1024)
  const queueFile = readStable(plan, 'diagnostic/final-queue-contract.json')
  if (
    source.sha256 !== pins.frontend ||
    manifestFile.sha256 !== pins.manifest ||
    queueFile.sha256 !== pins.queue
  )
    fail()
  const material = JSON.parse(source.bytes.toString('utf8'))
  const frontend = validateTeachingMaterial(material)
  const original = JSON.parse(material.historyText)
  const baseline = original.state
  const ids = baseline.tasks.map(task => task.id)
  const manifest = JSON.parse(manifestFile.bytes.toString('utf8'))
  const queue = JSON.parse(queueFile.bytes.toString('utf8'))
  if (
    frontend.tasks !== 288 ||
    frontend.successWithToken !== 180 ||
    manifest.snapshotSha256 !== pins.frontend ||
    JSON.stringify(manifest.taskIds) !== JSON.stringify(ids) ||
    JSON.stringify(queue.taskIds) !== JSON.stringify(ids) ||
    queue.paused !== true ||
    queue.running !== 0
  )
    fail()
  const files = new Map(manifest.files.map(record => [record.relative, record]))
  if (files.size !== manifest.files.length) fail()
  const proofs = []
  const readResult = (id, suffix, optional = false) => {
    const relative = `note_results/${id}${suffix}`
    const record = files.get(relative)
    if (!record && optional) return null
    if (!record || !/^[A-Za-z0-9-]{1,128}$/.test(id)) fail()
    const checked = readStable(path.join(old, 'backend-frozen'), relative)
    for (const key of ['size', 'mtimeNs', 'sha256']) if (checked[key] !== record[key]) fail()
    proofs.push({ relative, sha256: checked.sha256, mtimeNs: checked.mtimeNs, size: checked.size })
    return { value: JSON.parse(checked.bytes.toString('utf8')), record }
  }
  const records = baseline.tasks
    .filter(task => task.status === 'SUCCESS')
    .map(task => {
      const read = readResult(task.id, '.json')
      const status = readResult(task.id, '.status.json', true)?.value ?? {}
      validateTeachingBackendResult({ taskId: task.id, result: read.value, frozenTaskIds: ids })
      strictInspect(status)
      return {
        id: task.id,
        result: read.value,
        status,
        token: `${read.record.mtimeNs}:${read.record.size}`,
      }
    })
  const replay = assembleReplay(baseline, records, queue.rows)
  const seed = makeReplaySeed(
    baseline,
    replay.targets.map(target => target.id)
  )
  const variant = makeVariant(material, 'b')
  if (
    !jsonEquivalent(seed, JSON.parse(variant.material.historyText).state) ||
    replay.targets.length !== 180
  )
    fail()
  const copyFiles = { 'history.json': material.historyText, 'replay.json': JSON.stringify(replay) }
  const hashes = {}
  let bytes = 0
  for (const [name, text] of Object.entries(copyFiles)) {
    fs.writeFileSync(path.join(copyRoot, name), text, { flag: 'wx', encoding: 'utf8' })
    const written = fs.readFileSync(path.join(copyRoot, name))
    if (digest(written) !== digest(text)) fail()
    hashes[name] = digest(written)
    bytes += written.length
  }
  // 在准备结束时再次逐份回核，不把旧通过报告当作当前来源证明。
  for (const proof of proofs) {
    const checked = readStable(path.join(old, 'backend-frozen'), proof.relative)
    for (const key of ['size', 'mtimeNs', 'sha256']) if (checked[key] !== proof[key]) fail()
  }
  if (
    readStable(old, 'frontend-snapshot.md', 256 * 1024 * 1024).sha256 !== pins.frontend ||
    readStable(old, 'backend-manifest.json').sha256 !== pins.manifest ||
    readStable(plan, 'diagnostic/final-queue-contract.json').sha256 !== pins.queue
  )
    fail()
  fs.writeFileSync(path.join(copyRoot, 'proof.json'), JSON.stringify({ schema: 1, pins, hashes }), {
    flag: 'wx',
    encoding: 'utf8',
  })
  const statistics = {
    passed: true,
    tasks: 288,
    targets: 180,
    resultFiles: records.length,
    sourceFilesVerified: proofs.length + 3,
    bytes,
    originalRead: false,
    backendStarted: false,
  }
  fs.writeFileSync(path.join(copyRoot, 'preparation.json'), JSON.stringify(statistics), {
    flag: 'wx',
    encoding: 'utf8',
  })
  return statistics
}

export function loadProductionReplay() {
  const proof = JSON.parse(readStable(copyRoot, 'proof.json').bytes.toString('utf8'))
  if (proof.schema !== 1 || !jsonEquivalent(proof.pins, pins)) fail()
  const read = name => {
    const checked = readStable(copyRoot, name, 256 * 1024 * 1024)
    if (checked.sha256 !== proof.hashes[name]) fail()
    return JSON.parse(checked.bytes.toString('utf8'))
  }
  const baseline = read('history.json').state
  const replay = read('replay.json')
  if (baseline.tasks.length !== 288 || replay.targets.length !== 180) fail()
  return {
    baseline,
    ...replay,
    seed: makeReplaySeed(
      baseline,
      replay.targets.map(target => target.id)
    ),
  }
}

/** 已知端点只读回放；任何业务写操作、任意路径和未知任务一律拒绝。 */
export function routeProductionReplay(dataset, method, pathname, body) {
  if (method === 'GET' && pathname === '/__startup/seed')
    return {
      state: dataset.seed,
      targets: dataset.targets.map(({ id, token }) => ({ id, token })),
    }
  if (method === 'POST' && pathname === '/__startup/api/tasks/state_snapshot') {
    if (
      !Array.isArray(body?.tasks) ||
      body.tasks.length > 100 ||
      body.tasks.some(task => !dataset.snapshots.some(row => row.task_id === task.task_id))
    )
      fail()
    return {
      code: 0,
      msg: '',
      data: {
        results: body.tasks.map(task =>
          dataset.snapshots.find(row => row.task_id === task.task_id)
        ),
      },
    }
  }
  const match =
    method === 'GET' && /^\/__startup\/api\/task_status\/([A-Za-z0-9-]+)$/.exec(pathname)
  if (match && Object.hasOwn(dataset.results, match[1]))
    return { code: 0, msg: '', data: dataset.results[match[1]] }
  if (method === 'POST' && pathname === '/__startup/verify') {
    const inspect = actual =>
      inspectHistory({
        baseline: dataset.baseline,
        actual,
        targets: dataset.targets,
        expectedTaskCount: dataset.baseline.tasks.length,
        expectedTargetCount: dataset.targets.length,
      })
    const memory = inspect(body?.memory)
    const disk = inspect(body?.persisted)
    const equal = jsonEquivalent(
      historyProjection(body?.memory),
      historyProjection(body?.persisted)
    )
    return {
      passed: memory.passed && disk.passed && equal,
      memory,
      disk,
      memoryMatchesPersistence: equal,
    }
  }
  fail()
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    if (process.argv[2] !== 'prepare') fail()
    console.info(JSON.stringify(prepareProductionReplay()))
  } catch {
    console.info(JSON.stringify({ passed: false, category: '冻结副本准备未通过，停止且保留现状' }))
    process.exitCode = 1
  }
}
