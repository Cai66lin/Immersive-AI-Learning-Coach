const test=require('node:test')
const assert=require('node:assert/strict')
const {storage,deferred,repository}=require('./helpers/desktopNoteExperience.cjs')
const withDisk=async callback=>{const previous=global.window;global.window={localStorage:storage()};try{await callback()}finally{if(previous===undefined)delete global.window;else global.window=previous}}
test('同笔记并发可见请求只发一次，成功后复用资源',()=>withDisk(async()=>{
  let calls=0;const waiting=deferred()
  const fixture=repository({cacheCover:()=>{calls++;return waiting.promise}})
  const {ensureCover}=fixture.load('store/noteRepository/covers.ts')
  const first=ensureCover('note-1'),second=ensureCover('note-1')
  waiting.resolve({state:'available',resource_id:'hash-1'})
  assert.deepEqual(await first,await second);await ensureCover('note-1');assert.equal(calls,1)
}))
test('传输不确定跨重开不自动重发，明确重试才请求',()=>withDisk(async()=>{
  let calls=0;const api={cacheCover:async()=>{calls++;throw Error('synthetic')}}
  const first=repository(api).load('store/noteRepository/covers.ts');await first.ensureCover('note-1')
  const second=repository(api).load('store/noteRepository/covers.ts');await second.ensureCover('note-1')
  assert.equal(calls,1);await second.ensureCover('note-1',true);assert.equal(calls,2)
}))
test('关闭和笔记被移除时不新增请求或迟到复活',()=>withDisk(async()=>{
  let calls=0;const waiting=deferred(),fixture=repository({cacheCover:()=>{calls++;return waiting.promise}})
  const {ensureCover}=fixture.load('store/noteRepository/covers.ts')
  fixture.closing.closing=true;await ensureCover('note-1');assert.equal(calls,0)
  fixture.closing.closing=false;const work=ensureCover('note-1');fixture.store.setState({notes:{}})
  waiting.resolve({state:'available',resource_id:'hash-1'});await work;assert.deepEqual(fixture.store.getState().notes,{})
}))
test('无法持久记录尝试时不自动发起网络请求',()=>withDisk(async()=>{
  global.window.localStorage.setItem=()=>{throw Error('synthetic')};let calls=0
  const fixture=repository({cacheCover:async()=>{calls++;return {state:'available',resource_id:'hash'}}})
  const {ensureCover}=fixture.load('store/noteRepository/covers.ts')
  assert.equal((await ensureCover('note-1')).state,'failed');assert.equal(calls,0)
  await ensureCover('note-1',true);assert.equal(calls,1)
}))

test('列表组件进入可见区域才获取，失败显示明确重试入口',async()=>{
  const {component,nodes,text}=require('./helpers/noteTransferSettings.cjs')
  const previous=global.IntersectionObserver,observers=[];let requests=0
  global.IntersectionObserver=class {constructor(callback){this.callback=callback;observers.push(this)}observe(){}disconnect(){}}
  try{
    const view=component('pages/HomePage/components/NoteCover.tsx',{
      '@/utils/apiBase':{apiUrl:path=>path},
      '@/store/noteRepository':{useNoteRepository:select=>select({notes:{'note-1':{cover:{state:'uncached'}}}})},
      '@/store/noteRepository/covers':{ensureCover:async()=>{requests++;return {state:'failed'}}},
    })
    view.render({noteId:'note-1'});await view.flush();assert.equal(requests,0)
    observers[0].callback([{isIntersecting:false}]);assert.equal(requests,0)
    observers[0].callback([{isIntersecting:true}]);observers[0].callback([{isIntersecting:true}]);await view.flush()
    assert.equal(requests,1)
    const retry=nodes(view.tree()).find(node=>node.type==='button'&&node.props['aria-label']==='重试加载封面')
    assert.ok(retry);assert.match(text(retry),/重试封面/)
    view.unmount()
  }finally{if(previous===undefined)delete global.IntersectionObserver;else global.IntersectionObserver=previous}
})
