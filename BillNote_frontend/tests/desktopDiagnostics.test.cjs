const test=require('node:test')
const assert=require('node:assert/strict')
const {makeLoader}=require('./helpers/desktopNoteExperience.cjs')
const {safeProjectEntry,projectLog,mergeProjectEntries}=makeLoader({'@/utils/apiBase':{isProjectDesktop:true}})('components/BackendHealth/useBackendEvents.ts')
const entry=(seq=1,extra={})=>({seq,ts:1000,service:'backend',event:'ready',category:'none',exit_code:null,...extra})
test('仅固定事件类别进入展示，原文及认证字段不接收',()=>{
  assert.ok(safeProjectEntry(entry()))
  for(const extra of [{text:'synthetic-private'},{body:'synthetic-private'},{authorization:'synthetic-key'},{event:'synthetic-private'},{category:'synthetic-private'},{service:'unknown'},{exit_code:1}])
    assert.equal(safeProjectEntry(entry(1,extra)),null)
})
test('显示文字由本机固定映射生成，退出来源与退出码保持',()=>{
  const log=projectLog(entry(2,{service:'agent',event:'exited',exit_code:7}))
  assert.equal(log.service,'agent');assert.match(log.text,/退出码 7/)
  assert.equal(projectLog(entry()).text,'服务已就绪')
})
test('启动回放与实时事件去重按序合并，旧回放不覆盖实时记录',()=>{
  const result=mergeProjectEntries([entry(2)], [entry(1),entry(2,{service:'agent'}),entry(3)])
  assert.deepEqual(result.map(v=>v.seq),[1,2,3]);assert.equal(result[1].service,'backend')
})
test('面板缓冲有界且不因畸形记录恢复原始文本',()=>{
  const result=mergeProjectEntries([],Array.from({length:500},(_,i)=>entry(i+1)).concat({text:'synthetic-private'}))
  assert.equal(result.length,400);assert.equal(result[0].seq,101)
  assert.ok(result.every(value=>!JSON.stringify(projectLog(value)).includes('synthetic-private')))
})

for(const profile of [{name:'项目版',isProjectDesktop:true},{name:'安装版',isProjectDesktop:false}])
test(profile.name+'真实订阅先于回放，两服务独立显示且复制仅含安全中文记录', async()=>{
  const previousWindow=global.window, navigatorDescriptor=Object.getOwnPropertyDescriptor(global,'navigator')
  const states=[],refs=[],effects=[],listeners=new Map(),requests=[]
  const {deferred}=require('./helpers/desktopNoteExperience.cjs'),replay=deferred()
  let cursor=0,copied=''
  global.window={__TAURI_INTERNALS__:{}}
  Object.defineProperty(global,'navigator',{configurable:true,value:{clipboard:{writeText:async value=>{copied=value}}}})
  try {
    const hook=makeLoader({
      '@/utils/apiBase':{isProjectDesktop:profile.isProjectDesktop,isDesktopWorkspace:true},
      react:{useState:initial=>{const i=cursor++;if(!(i in states))states[i]=initial;return [states[i],v=>{states[i]=v}]},
        useRef:initial=>refs[cursor++]||=( {current:initial}),useEffect:fn=>{cursor++;effects.push(fn)}},
      '@tauri-apps/api/event':{listen:async(name,callback)=>{listeners.set(name,callback);return ()=>listeners.delete(name)}},
      '@tauri-apps/api/core':{invoke:async name=>{requests.push(name);return replay.promise}},
    })('components/BackendHealth/useBackendEvents.ts').useBackendEvents
    const render=()=>{cursor=0;return hook()}
    render();const cleanup=effects.shift()()
    await new Promise(resolve=>setImmediate(resolve))
    assert.deepEqual(requests,['project_diagnostic_snapshot'])
    listeners.get('project-diagnostic')({payload:entry(3,{service:'agent',event:'exited',exit_code:7})})
    listeners.get('project-diagnostic')({payload:{...entry(4),body:'synthetic-private'}})
    replay.resolve([entry(1),entry(2,{service:'agent'}),entry(3,{service:'agent',event:'exited',exit_code:7})])
    await new Promise(resolve=>setImmediate(resolve))
    const current=render()
    assert.equal(current.logs.length,3);assert.equal(current.serviceStates.backend.event,'ready')
    assert.equal(current.serviceStates.agent.exitCode,7)
    assert.equal(await current.copyLogs(),true)
    assert.match(copied,/主后端/);assert.match(copied,/学习服务/);assert.match(copied,/退出码 7/)
    assert.doesNotMatch(copied,/synthetic-private|body|authorization/)
    if(profile.isProjectDesktop) {
      await assert.rejects(current.restart(),/正常关闭/)
      assert.deepEqual(requests,['project_diagnostic_snapshot'])
    } else {
      await current.restart()
      assert.deepEqual(requests,['project_diagnostic_snapshot','restart_backend_sidecar'])
    }
    cleanup();assert.equal(listeners.size,0)
  } finally {
    if(previousWindow===undefined)delete global.window;else global.window=previousWindow
    if(navigatorDescriptor)Object.defineProperty(global,'navigator',navigatorDescriptor);else delete global.navigator
  }
})
