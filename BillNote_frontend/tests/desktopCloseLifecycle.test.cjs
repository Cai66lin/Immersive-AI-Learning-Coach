const test=require('node:test')
const assert=require('node:assert/strict')
const {makeLoader,closeChain}=require('./helpers/desktopNoteExperience.cjs')
function fixture(state={}){
  const value={pendingWrites:0,failedWrites:{},phase:'ready',...state};let flushed=0
  const load=makeLoader({'./index':{useNoteRepository:{getState:()=>value},freezeRepositoryReads:()=>{},settleRepositoryReads:async()=>{}},
    './readingSession':{readingSession:{flush:()=>{flushed++}}},'./covers':{settleCovers:async()=>{}}})
  return {value,...load('store/noteRepository/close.ts'),flushed:()=>flushed}
}
test('组合冻结与真实同步链允许无脏写关闭，不新发列表请求',async()=>{
  const f=closeChain()
  try{
    await f.mount();assert.equal(f.repository.useNoteRepository.getState().phase,'ready')
    const reads=f.calls.filter(value=>value==='repository-status').length
    await f.request(101);assert.deepEqual(f.finished,[101])
    assert.equal(f.calls.filter(value=>value==='repository-status').length,reads)
    assert.ok(f.calls.indexOf('desktop_finish_close')>f.calls.indexOf('history-saved'))
    assert.ok(f.calls.includes('session-saved'))
  }finally{f.cleanup()}
})

test('组合关闭等待已有读取结束，冻结后的false不伪造脏写',async()=>{
  const {deferred}=require('./helpers/desktopNoteExperience.cjs'),readGate=deferred(),f=closeChain({readGate})
  try{
    await f.mount();f.repository.useNoteRepository.setState({phase:'ready'})
    await f.request(102);assert.deepEqual(f.finished,[])
    readGate.resolve();await f.view.flush();assert.deepEqual(f.finished,[102])
    assert.equal(f.calls.filter(value=>value==='repository-status').length,1)
  }finally{readGate.resolve();f.cleanup()}
})

test('组合关闭等待必要写入且不清零待写状态',async()=>{
  const f=closeChain()
  try{
    await f.mount();f.repository.useNoteRepository.setState({pendingWrites:1})
    await f.request(103);assert.deepEqual(f.finished,[]);assert.equal(f.repository.useNoteRepository.getState().pendingWrites,1)
    f.repository.useNoteRepository.setState({pendingWrites:0})
    await new Promise(resolve=>setTimeout(resolve,20));await f.view.flush();assert.deepEqual(f.finished,[103])
  }finally{f.repository.useNoteRepository.setState({pendingWrites:0});f.cleanup()}
})

test('组合关闭写失败仍保留窗口及未签收错误',async()=>{
  const f=closeChain()
  try{
    await f.mount();f.repository.useNoteRepository.setState({failedWrites:{reading:'synthetic-write-failed'}})
    await f.request(104);assert.deepEqual(f.finished,[]);assert.ok(f.calls.includes('desktop_close_failed'))
    assert.match(f.text(f.view.tree()),/保存待确认/)
    assert.deepEqual(f.repository.useNoteRepository.getState().failedWrites,{reading:'synthetic-write-failed'})
  }finally{f.cleanup()}
})

test('组合关闭的纯读取失败不阻止必要保存核对',async()=>{
  const f=closeChain({readFailure:true})
  try{
    await f.mount();assert.equal(f.repository.useNoteRepository.getState().phase,'error')
    await f.request(105);assert.deepEqual(f.finished,[105])
    assert.ok(f.calls.includes('reading-saved'));assert.ok(f.calls.includes('chat-saved'))
  }finally{f.cleanup()}
})

test('组合取消及换代后旧关闭链不能交付确认',async()=>{
  const f=closeChain()
  try{
    await f.mount();f.repository.useNoteRepository.setState({pendingWrites:1})
    await f.request(106);f.cancel(106);f.repository.useNoteRepository.setState({pendingWrites:0})
    await new Promise(resolve=>setTimeout(resolve,20));await f.view.flush()
    assert.deepEqual(f.finished,[]);assert.equal(f.status.closing,false)
    await f.request(107);assert.deepEqual(f.finished,[107])
  }finally{f.repository.useNoteRepository.setState({pendingWrites:0});f.cleanup()}
})

test('组合任务核对之后后端封存拒绝仍保留窗口',async()=>{
  const f=closeChain({sealFailure:true})
  try{
    await f.mount();await f.request(108);assert.deepEqual(f.finished,[])
    assert.match(f.text(f.view.tree()),/synthetic-seal-failed/);assert.ok(f.calls.includes('history-saved'))
  }finally{f.cleanup()}
})

test('非项目模式退出核对原任务，退场学习入口不参与',async()=>{
  const f=closeChain({legacy:true})
  try{
    await f.mount();await f.request(109);assert.deepEqual(f.finished,[109])
    assert.equal(f.calls.includes('legacy-learning'),false);assert.equal(f.calls.includes('repository-status'),false)
    assert.equal(f.calls.includes('session-saved'),false)
  }finally{f.cleanup()}
})

test('等待在途写收敛后才确认本机阅读选择',async()=>{
  const f=fixture({pendingWrites:1});const work=f.confirmRepositorySaved(()=>{})
  assert.equal(f.flushed(),0);setTimeout(()=>{f.value.pendingWrites=0},5)
  await work;assert.equal(f.flushed(),1)
})
test('真实保存失败保留错误，不以纯读取失败规则放行',async()=>{
  const f=fixture({failedWrites:{reading:'synthetic'}})
  await assert.rejects(f.confirmRepositorySaved(()=>{}),/保存待确认/)
  assert.equal(f.flushed(),0);assert.deepEqual(f.value.failedWrites,{reading:'synthetic'})
})
test('无脏写时纯列表读取错误不冒称未保存',async()=>{
  const f=fixture({phase:'error'});await f.confirmRepositorySaved(()=>{});assert.equal(f.flushed(),1)
})
test('换代的退出尝试不能交付确认',async()=>{
  const f=fixture();await assert.rejects(f.confirmRepositorySaved(()=>{throw Error('旧轮次')}),/旧轮次/)
  assert.equal(f.flushed(),0)
})
test('在途等待达到期限不清零脏写或放弃数据',async()=>{
  const f=fixture({pendingWrites:1}),original=Date.now;let times=0
  Date.now=()=>times++?10000:0
  try{await assert.rejects(f.waitRepositoryWrites(),/仍有未确认保存/)}finally{Date.now=original}
  assert.equal(f.value.pendingWrites,1);assert.equal(f.flushed(),0)
})

test('纯阅读加载失败可关闭，但依赖该读取的真实改动必须先保存',async()=>{
  const load=makeLoader({}, {VITE_BILINOTE_NOTE_STORAGE:'repository-v1'})
  const status=load('store/persistenceStatus.ts');status.setClosingPreparation(true)
  const {createReadingRepository}=load('store/readingPosition/index.ts')
  let unavailable=true,writes=0
  const repo=createReadingRepository({get:async()=>{if(unavailable)throw Error('synthetic-read');return {schema:1,progress:0}},set:async()=>{writes++},keys:async()=>[],remove:async()=>{}})
  const key='["note-1","markdown","revision-1"]'
  await assert.rejects(repo.load(key),/synthetic-read/)
  await repo.flush()
  await assert.rejects(repo.save(key,{schema:1,progress:.5}),/synthetic-read/)
  await assert.rejects(repo.flush())
  unavailable=false;await repo.retry();assert.equal(writes,1)
})

function guardFixture(reading,chat){
  const {component,text}=require('./helpers/noteTransferSettings.cjs')
  const events=new Map(),calls=[],saved={closing:false}
  const view=component('components/DesktopCloseGuard.tsx',{
    antd:{Modal:'modal',Button:'button'},
    '@tauri-apps/api/core':{invoke:async(name)=>{calls.push(name);return true}},
    '@tauri-apps/api/event':{listen:async(name,handler)=>{events.set(name,handler);return ()=>events.delete(name)}},
    '@/store/persistenceStatus':{setClosingPreparation:value=>{saved.closing=value},persistenceErrorMessage:error=>error.message},
    '@/store/taskStore/persistence':{flushTaskPersistence:async()=>{calls.push('history')}},
    '@/store/readingPosition':{flushReadingPositions:async()=>{calls.push('reading');await reading()}},
    '@/store/chatStore/persistence':{flushChatPersistence:async()=>{calls.push('chat');await chat()}},
    '@/services/taskSyncCoordinator':{reconcileTasksForClose:async()=>{calls.push('reconcile')}},
    '@/store/learningAgentStore':{prepareLearningAgentClose:async()=>{},setLearningAgentClosing:()=>{}},
    '@/utils/apiBase':{isProjectDesktop:true},
    '@/store/taskStore/taskTrash':{flushTaskTrash:async()=>{},setTaskTrashClosing:()=>{}},
    '@/store/noteRepository':{isNoteRepository:true},
    '@/store/noteRepository/close':{freezeRepositoryReads:()=>{},settleRepositoryPreparation:async()=>{},confirmRepositorySaved:async current=>{current();calls.push('confirmed')}},
  },{__TAURI_INTERNALS__:{},dispatchEvent:()=>{}})
  return {view,events,calls,saved,text}
}
test('关闭协调等待阅读与问答汇合，之后才检查历史与请求正常退出',async()=>{
  const {deferred}=require('./helpers/desktopNoteExperience.cjs'),reading=deferred(),chat=deferred()
  const f=guardFixture(()=>reading.promise,()=>chat.promise);f.view.render();await f.view.flush()
  f.events.get('desktop-close-requested')({payload:1});await f.view.flush()
  assert.equal(f.calls.includes('history'),false);assert.equal(f.calls.includes('desktop_finish_close'),false)
  reading.resolve();await f.view.flush();assert.equal(f.calls.includes('history'),false)
  chat.resolve();await f.view.flush()
  assert.ok(f.calls.indexOf('history')>f.calls.indexOf('reading'))
  assert.ok(f.calls.indexOf('desktop_finish_close')>f.calls.indexOf('confirmed'))
  f.view.unmount()
})
test('真实保存失败即使其他保存迟到完成也不放行退出',async()=>{
  const {deferred}=require('./helpers/desktopNoteExperience.cjs'),chat=deferred()
  const f=guardFixture(async()=>{throw Error('synthetic-write-failed')},()=>chat.promise)
  f.view.render();await f.view.flush();f.events.get('desktop-close-requested')({payload:2});await f.view.flush()
  assert.ok(f.calls.includes('desktop_close_failed'));assert.equal(f.calls.includes('desktop_finish_close'),false)
  chat.resolve();await f.view.flush();assert.equal(f.calls.includes('desktop_finish_close'),false)
  assert.match(f.text(f.view.tree()),/synthetic-write-failed/);f.view.unmount()
})

test('阅读钩子纯读取失败不在退出时制造保存，主动阅读后的改动仍需确认',async()=>{
  const savedGlobals=Object.fromEntries(['window','document','ResizeObserver','cancelAnimationFrame','requestAnimationFrame'].map(key=>[key,Object.getOwnPropertyDescriptor(global,key)]))
  const previousError=console.error
  try {
    console.error=()=>{}
    for(const activeRead of [false,true]) {
      const events=new Map(),effects=[],positions=[],notices=[];let flush,closing=false
      const viewport={clientWidth:500,dataset:{readingIdentity:'key:content'},querySelector:()=>null,
        addEventListener:(name,handler)=>events.set(name,handler),removeEventListener:name=>events.delete(name)}
      global.window={addEventListener:()=>{},removeEventListener:()=>{}}
      global.document={hidden:false,addEventListener:()=>{},removeEventListener:()=>{}}
      global.ResizeObserver=class {observe(){}disconnect(){}}
      global.cancelAnimationFrame=()=>{};global.requestAnimationFrame=()=>1
      const load=makeLoader({
        react:{useState:()=>[viewport,()=>{}],useCallback:value=>value,useLayoutEffect:fn=>effects.push(fn)},
        'react-hot-toast':{error:value=>notices.push(value)},
        '../utils/readingPosition':{contentIdentity:()=> 'content',captureReadingPosition:()=>({schema:1,progress:.5}),resolveReadingTop:()=>0},
        '@/store/readingPosition':{readingKey:()=> 'key',readingPositions:{peek:()=>null,load:async()=>{throw Error('合成读取失败')},save:async(key,value)=>{positions.push(value);throw Error('原记录未读，不能确认保存')}},registerReadingFlush:fn=>{flush=fn;return ()=>{}}},
        '@/store/persistenceStatus':{getPersistenceStatus:()=>({closing})},
        '@/store/noteRepository':{isNoteRepository:true},
      })
      load('pages/HomePage/hooks/useReadingPosition.ts').useReadingPosition({taskId:'note-1',version:'revision-1',kind:'markdown',content:'合成正文'})
      const cleanup=effects[0]();await new Promise(resolve=>setImmediate(resolve))
      assert.match(notices[0],/读取失败/)
      if(activeRead)events.get('wheel')()
      closing=true
      if(activeRead)await assert.rejects(flush(),/不能确认保存/);else await flush()
      assert.equal(positions.length,activeRead?1:0)
      cleanup()
    }
  }finally{
    console.error=previousError
    for(const [key,descriptor]of Object.entries(savedGlobals))if(descriptor)Object.defineProperty(global,key,descriptor);else delete global[key]
  }
})
