import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import BackendLogPanel from '../src/components/BackendHealth/BackendLogPanel'
import MediaHealthDetails from '../src/components/BackendHealth/MediaHealthDetails'
import Monitor from '../src/pages/SettingPage/Monitor'
import request from '../src/utils/request'
import type { MediaHealth, MediaRefresh } from '../src/services/system'
import '../src/index.css'

// 全部接口是虚构替身，不连接用户后端，不读写 Windows 环境。
let outcome: MediaRefresh['status'] = 'busy'
let notify: (() => void) | undefined
let media: MediaHealth = { status: 'ok', checking: false, verified_at: null, error: null, tools: {
  ffmpeg: { path: 'D:\\中文 空格\\工具\\ffmpeg.exe', status: 'ok', verified_at: null },
  ffprobe: { path: 'D:\\中文 空格\\工具\\ffprobe.exe', status: 'ok', verified_at: null },
} }
const messages: Record<MediaRefresh['status'], string> = {
  applied: '已应用当前 Windows Path，媒体队列已恢复',
  busy: '存在执行中的活动：生成／补图、索引；空闲后请重新点击检测',
  checking: '另一次环境检测正在执行；空闲后请重新点击检测',
  read_failed: '读取最新 Path 失败：测试权限不足；未应用新 Path，媒体队列仍暂停',
  validation_failed: '最新配置中未找到 ffprobe 程序；未应用新 Path，媒体队列仍暂停',
}
const queue = () => ({ paused: media.status === 'error', counts: { queued: 6, running: 0 }, reason: media.error })
request.defaults.adapter = async config => {
  let data
  if (config.url === '/deploy_status') data = { backend: { status: 'running', port: 8483 },
    cuda: { available: false, gpu_name: null }, whisper: { model_size: 'tiny', transcriber_type: 'fast-whisper', downloaded: false },
    ffmpeg: { available: media.status === 'ok', ...media }, queue: queue() }
  else if (config.url === '/media_health/verify') {
    await new Promise(resolve => setTimeout(resolve, 250))
    const failed = outcome === 'read_failed' || outcome === 'validation_failed'
    const refresh: MediaRefresh = { status: outcome, applied: outcome === 'applied', message: messages[outcome],
      candidate_tools: outcome === 'validation_failed' ? { ffmpeg: { path: 'D:\\新目录\\ffmpeg.exe', status: 'ok' },
        ffprobe: { path: null, status: 'error' } } : null }
    if (failed || outcome === 'applied') media = { ...media, status: failed ? 'error' : 'ok',
      error: failed ? { kind: outcome, message: messages[outcome], tool: 'ffprobe' } : null, refresh }
    data = { media_health: media, queue: queue(), refresh }
    notify?.()
  } else throw new Error('隔离验收禁止其他接口请求')
  return { data: { code: 0, data }, status: 200, statusText: 'OK', headers: {}, config }
}

export function Harness() {
  const [view, setView] = useState('窄栏')
  const [revision, update] = useState(0)
  useEffect(() => { notify = () => update(value => value + 1); return () => { notify = undefined } }, [])
  return <main className="h-screen min-w-0 bg-neutral-50 p-3">
    <div className="mb-4 flex flex-wrap gap-3 text-sm">
      <span>独立虚构响应，不操作用户实例</span>
      {['窄栏', '部署监控', '后端面板'].map(name => <button key={name} onClick={() => setView(name)}>{name}</button>)}
      {Object.entries(messages).map(([name, message]) => <button key={name} title={message}
        onClick={() => { outcome = name as MediaRefresh['status']; update(value => value + 1) }}>模拟 {name}</button>)}
    </div>
    <div className="text-xs text-gray-500">本次替身结果：{outcome} · 界面修订 {revision}</div>
    {view === '窄栏' && <section className="mt-4 w-[280px] max-w-full border bg-white p-3"><MediaHealthDetails media={media} queue={queue()} /></section>}
    {view === '部署监控' && <section className="h-[850px] min-w-0 max-w-[900px]"><Monitor /></section>}
    {view === '后端面板' && <BackendLogPanel status="running" exitCode={null} logs={[]} health="green"
      onRestart={async () => { throw new Error('禁止重启') }} onCopyLogs={async () => false}
      onClose={() => setView('窄栏')} media={media} queue={queue()} />}
  </main>
}
createRoot(document.getElementById('root')!).render(<Harness />)
