const test=require('node:test')
const assert=require('node:assert/strict')
const {makeLoader,storage,deferred}=require('./helpers/desktopNoteExperience.cjs')
const {createReadingSession,restoreReadingChoice}=makeLoader()('store/noteRepository/readingSession.ts')
test('启动记录仅含身份，重开保持原修订而不保存正文',()=>{
  const disk=storage(), first=createReadingSession(()=>disk)
  first.save('note-1','revision-2')
  const stored=JSON.parse([...disk.data.values()][0])
  assert.deepEqual(Object.keys(stored).sort(),['noteId','revisionId','schema'])
  assert.deepEqual(createReadingSession(()=>disk).read(),{schema:1,noteId:'note-1',revisionId:'revision-2'})
})
test('损坏或拒绝读取不覆盖原选择',()=>{
  const disk=storage();disk.data.set('bilinote.repository.last-reading.v1','invalid')
  assert.throws(()=>createReadingSession(()=>disk).read(),/暂不可用/)
  assert.equal([...disk.data.values()][0],'invalid')
})
test('写入失败保留本机意图，明确冲刷后才确认保存',()=>{
  const disk=storage();let unavailable=true
  const session=createReadingSession(()=>({...disk,setItem:(key,value)=>{if(unavailable)throw Error('synthetic');disk.setItem(key,value)}}))
  assert.throws(()=>session.save('note-1','revision-2'),/尚未确认保存/)
  assert.throws(()=>session.flush(),/尚未确认保存/)
  unavailable=false;session.flush();assert.equal(session.read().revisionId,'revision-2')
})
test('失效笔记或修订不暗换成其他内容',async()=>{
  const disk=storage(),session=createReadingSession(()=>disk);session.save('note-1','revision-old')
  let selected=0
  const target={exists:()=>true,current:()=>true,load:async()=>({revisions:[{id:'revision-new'}]}),select:()=>selected++}
  await assert.rejects(restoreReadingChoice(session,target),/版本暂不可用/)
  await assert.rejects(restoreReadingChoice(session,{...target,exists:()=>false}),/笔记已不可用/)
  assert.equal(selected,0)
})
test('迟到读取不能覆盖用户新的选择',async()=>{
  const disk=storage(),session=createReadingSession(()=>disk);session.save('note-1','revision-2')
  const waiting=deferred();let current=true,selected=0
  const result=restoreReadingChoice(session,{exists:()=>true,current:()=>current,load:()=>waiting.promise,select:()=>selected++})
  current=false;waiting.resolve({revisions:[{id:'revision-2'}]})
  assert.equal(await result,false);assert.equal(selected,0)
})
test('有效选择只读取原笔记并在版本核实后打开',async()=>{
  const disk=storage(),session=createReadingSession(()=>disk);session.save('note-1','revision-2')
  const calls=[]
  assert.equal(await restoreReadingChoice(session,{exists:()=>true,current:()=>true,load:async id=>{calls.push(id);return {revisions:[{id:'revision-2'}]}},select:id=>calls.push('open:'+id)}),true)
  assert.deepEqual(calls,['note-1','open:note-1'])
})
