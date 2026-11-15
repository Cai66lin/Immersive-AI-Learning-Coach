/** 合成状态、延迟与本机视图存储，不访问真实浏览器资料。 */
const makeLoader = require('./loadTypescript.cjs')
function storage() {
  const data = new Map()
  return { data, getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) }
}
function deferred() { let resolve, reject; const promise = new Promise((yes,no) => { resolve=yes; reject=no }); return { promise, resolve, reject } }
function repository(api = {}, state = {}) {
  let value = { phase:'ready', notes:{ 'note-1':{ id:'note-1',cover:{ state:'uncached' } } }, pendingWrites:0,failedWrites:{},...state }
  const store = Object.assign(select => select(value), { getState:()=>value, setState: patch => { value={...value,...(typeof patch==='function'?patch(value):patch)} } })
  const closing={ closing:false }
  const load=makeLoader({ '@/store/noteRepository':{useNoteRepository:store}, './index':{useNoteRepository:store},
    '@/store/persistenceStatus':{getPersistenceStatus:()=>closing}, '@/services/noteRepository':{noteRepository:api} })
  return {store,closing,load}
}
/** 组合关闭链使用实际仓库／同步器，接口和原生进程仍为合成替身。 */
function closeChain(options={}) {
  const {component,text}=require('./noteTransferSettings.cjs')
  const effects=[],cleanups=[],events=new Map(),calls=[],finished=[],status={closing:false}
  const platform={setInterval:()=>1,clearInterval:()=>{},addEventListener:()=>{},removeEventListener:()=>{},dispatchEvent:()=>{}}
  const doc={hidden:false,addEventListener:()=>{},removeEventListener:()=>{}}
  const within=callback=>{
    const previousWindow=global.window,previousDocument=global.document
    global.window=platform;global.document=doc
    try{return callback()}finally{
      if(previousWindow===undefined)delete global.window;else global.window=previousWindow
      if(previousDocument===undefined)delete global.document;else global.document=previousDocument
    }
  }
  const create=initialize=>{
    let value
    const get=()=>value,set=patch=>{value={...value,...(typeof patch==='function'?patch(value):patch)}}
    value=initialize(set,get)
    return Object.assign(select=>select?select(value):value,{getState:get,setState:set})
  }
  class RequestError extends Error {constructor(category){super(category);this.category=category}}
  const taskState={tasks:[],updateTaskContents:()=>{},updateTaskContent:()=>{}}
  const taskStore=Object.assign(select=>select(taskState),{getState:()=>taskState,persist:{onFinishHydration:()=>()=>{}},subscribe:()=>()=>{}})
  const load=makeLoader({
    react:{useEffect:callback=>effects.push(callback)},zustand:{create},
    '@/services/noteRepository':{RepositoryRequestError:RequestError,noteRepository:{
      status:async()=>{calls.push('repository-status');if(options.readGate)await options.readGate.promise;if(options.readFailure)throw new RequestError('synthetic-read-failed');return {enabled:true,format:'bilinote-note-repository-v1',authority:'backend'}},
      list:async()=>{calls.push('repository-list');return {notes:[],removed:[],cursor:0,sequence:0,more:false,groups:[],memberships:[]}},
    }},
    '@/store/taskStore':{useTaskStore:taskStore},
    '@/services/note.ts':{get_task_status:async()=>{throw Error('unexpected-result-request')},getTaskStateSnapshots:async()=>({results:[]})},
    '@/pages/HomePage/utils/taskSync':{shouldPollTask:()=>false},
    '@/pages/HomePage/utils/taskControl':{isTaskActionLocked:()=>false},
    '@/services/taskSyncBatch':{createTaskSyncBatch:()=>({flush:()=>{},dispose:()=>{},add:()=>false}),yieldTaskSyncTurn:async()=>{}},
    '@/store/persistenceStatus':{getPersistenceStatus:()=>status},
    './readingSession':{readingSession:{flush:()=>calls.push('session-saved')}},'./covers':{settleCovers:async()=>{}},
    'react-hot-toast':Object.assign(()=>{},{success:()=>{}}),
  },{VITE_BILINOTE_NOTE_STORAGE:options.legacy?'legacy':'repository-v1'})
  const repository=load('store/noteRepository/index.ts'),close=load('store/noteRepository/close.ts')
  const coordinator=load('services/taskSyncCoordinator.ts'),polling=load('hooks/useTaskPolling.ts')
  within(()=>{polling.useTaskPolling();for(const effect of effects)cleanups.push(effect())})
  const view=component('components/DesktopCloseGuard.tsx',{
    antd:{Modal:'modal',Button:'button'},
    '@tauri-apps/api/core':{invoke:async(name,args)=>{calls.push(name);if(name==='desktop_finish_close'){if(options.sealFailure)throw Error('synthetic-seal-failed');if(args.discard)throw Error('unexpected-discard');finished.push(args.attempt)}return true}},
    '@tauri-apps/api/event':{listen:async(name,handler)=>{events.set(name,handler);return ()=>events.delete(name)}},
    '@/store/persistenceStatus':{setClosingPreparation:value=>{status.closing=value},persistenceErrorMessage:error=>error.message},
    '@/store/taskStore/persistence':{flushTaskPersistence:async()=>calls.push('history-saved')},
    '@/store/readingPosition':{flushReadingPositions:async()=>calls.push('reading-saved')},
    '@/store/chatStore/persistence':{flushChatPersistence:async()=>calls.push('chat-saved')},
    '@/services/taskSyncCoordinator':coordinator,
    '@/store/learningAgentStore':{prepareLearningAgentClose:async()=>calls.push('agent-saved'),setLearningAgentClosing:()=>{}},
    '@/utils/apiBase':{isProjectDesktop:!options.legacy},
    '@/store/taskStore/taskTrash':{flushTaskTrash:async()=>{},setTaskTrashClosing:()=>{}},
    '@/store/noteRepository':repository,'@/store/noteRepository/close':close,
  },{__TAURI_INTERNALS__:{},dispatchEvent:()=>{}})
  return {repository,calls,finished,status,view,text,
    mount:async()=>{view.render();await view.flush()},
    request:async id=>{events.get('desktop-close-requested')({payload:id});await view.flush()},
    cancel:id=>within(()=>events.get('desktop-close-cancelled')({payload:id})),
    cleanup:()=>{view.unmount();within(()=>{for(const cleanup of cleanups)cleanup?.()})},
  }
}
module.exports={makeLoader,storage,deferred,repository,closeChain}
