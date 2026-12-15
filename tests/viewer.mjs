// Exercise the compiled viewer without a WebView, a host profile or a running daemon.
import assert from "node:assert/strict"
import {pathToFileURL} from "node:url"
import {resolve} from "node:path"

globalThis.window={}
globalThis.location={hash:""}
globalThis.sessionStorage={getItem:()=>null}
const build=process.argv[2]||"apps/desktop/dist"
const {Workbench}=await import(pathToFileURL(resolve(build,"workbench.js")))
const {Client}=await import(pathToFileURL(resolve(build,"api.js")))
const nextTurn=()=>new Promise(resolve=>setImmediate(resolve))
const node=(name,size,kind="unknown")=>({name,uri:"vfs://synthetic/"+name,size,kind,area:"raw_evidence"})
function bench(nodes,api={}){
  const get=uri=>nodes.find(n=>n.uri===uri)
  const app={page:"bench",files:nodes,node:get,name:uri=>get(uri).name,paint(){},file:async uri=>get(uri),
    api:{page:async()=>({items:[],next:null}),...api}}
  return app.work=new Workbench(app)
}

{
  const a=bench([]).analysis
  const frame=(name,id,data)=>({name,id,uri:"vfs://synthetic/"+name,type:"edr",offset:36,
    data:{channel:1,id:"100",relative_seconds:0,frame:8,...data}})
  a.entries=[frame("long.blf","wide",{detail_paged:true}),frame("other.blf","basic",{signals:{Speed:"17.00"}})]
  const empty=a.chart().value
  assert.ok(empty.includes("edr-log")&&empty.includes("other.blf")&&empty.includes("fact-view")&&empty.includes("wide"))
  await a.act("edr-log",JSON.stringify([a.entries[1].uri,1,"100"]),{})
  assert.ok(a.chart().value.includes("17.00")&&a.chart().value.includes("<polyline"))
  a.entries.push(frame("other.blf","last",{detail_paged:true}))
  assert.ok(a.chart().value.includes("fact-view")&&a.chart().value.includes("last"))
}

{
  globalThis.document={querySelector:()=>null,getElementById:()=>null}
  const original=node("A.txt",128),later=node("B.txt",64)
  const pages=[]
  const work=bench([original,later],{call:async(method,args)=>{
    if(method==="agent.command")return {data:{method:"analysis.search",params:{uri:args.current}}}
    pages.push([method,args.uri,args.cursor??0])
    return {data:{items:[],next:pages.length<42?pages.length:null}}
  }})
  work.app.status={name:"本地测试"}
  work.tab="file"
  work.viewer.uri=original.uri
  await work.terminal.run("search --uri @current")
  work.viewer.uri=later.uri
  for(let i=1;i<42;i++)await work.terminal.more(String(i))
  assert.deepEqual(pages,Array.from({length:42},(_,i)=>["analysis.search",original.uri,i]))
  const history=work.terminal.render().value
  assert.equal(history.match(/class="console-result"/g).length,40)
  assert.equal(history.match(/检材 · A\.txt/g).length,40)
  assert.ok(!history.includes("console-next"))
  work.terminal.clear()
  assert.ok(!work.terminal.render().value.includes("console-result"))
  delete globalThis.document
}

{
  const pending=[]
  const work=bench([],{page:(_method,args,_cap,signal)=>new Promise(resolve=>pending.push({args,signal,resolve}))})
  const scope=work.analysis
  work.tab="analysis"
  scope.entries=[{type:"llm_service"}]
  scope.next=13
  const a=scope.act("analysis-kind","environment_entry",{})
  assert.equal(scope.entries.length,0)
  assert.equal(scope.next,null)
  const b=scope.act("analysis-kind","web_directive",{})
  assert.ok(pending[0].signal.aborted)
  pending[1].resolve({items:[{type:"web_directive"}],next:null})
  await b
  pending[0].resolve({items:[{type:"late"}],next:27})
  await a
  assert.deepEqual(scope.entries,[{type:"web_directive"}])
  assert.equal(scope.next,null)
  const c=scope.load()
  work.tab="file"
  assert.ok(pending[2].signal.aborted)
  pending[2].resolve({items:[],next:1})
  await c
  assert.deepEqual(scope.entries,[{type:"web_directive"}])
}

for(const encoding of ["utf-8","utf-16le","utf-16be"]){
  const utf8=encoding==="utf-8"
  const encode=s=>{
    const b=Buffer.from(s,utf8?"utf8":"utf16le")
    return encoding==="utf-16be"?b.swap16():b
  }
  for(const width of [4096,16384,65536]){
    const initial="\ufeff"+"a".repeat(utf8?width-4:width/2-2)
    const text=initial+(utf8?"校验":"🧭")+"中".repeat(width)+"\n下一行"
    const bytes=encode(text),target=node("sample.txt",bytes.length)
    const second=encode(text.split("\n")[0]+"\n").length
    const work=bench([target],{
      locate:async (_uri,line)=>({encoding,offset:line===2?second:0}),
      window:async (uri,offset,len,signal)=>{
        assert.equal(uri,target.uri)
        assert.ok(offset>=0&&offset<bytes.length)
        assert.ok(len>=4096&&len<=65536)
        signal.throwIfAborted()
        return bytes.subarray(offset,offset+len)
      }
    })
    const view=work.viewer
    const action=(act,id="",values={})=>view.act("viewer-"+act,id,values,{})
    view.chunk=width
    // Start inside a multibyte character without ever opening the first page.
    await work.open({uri:target.uri,offset:width,view:"text"})
    assert.equal(view.offset,encode(initial).length)
    assert.equal(view.ref.offset,width)
    assert.ok(!view.text().value.includes("�"))
    await action("mode","hex")
    assert.equal(view.focusAt,width)
    assert.equal(view.data[view.focusAt-view.offset],bytes[width])
    await action("seek","",{offset:String(width+1)})
    await action("mode","text")
    assert.equal(view.offset,encode(initial).length)
    assert.equal(view.ref.offset,width+1)
    await action("seek","",{offset:"0"})
    const pages=[]
    let pos=0
    while(pos<bytes.length){
      assert.equal(view.error,"")
      assert.equal(view.offset,pos)
      assert.ok(view.data.length>0)
      assert.ok(!view.text().value.includes("�"))
      pages.push(Buffer.from(view.data))
      pos+=view.data.length
      if(pos<bytes.length)await action("page","1")
    }
    assert.deepEqual(Buffer.concat(pages),bytes)
    for(const page of pages.reverse()){
      assert.deepEqual(Buffer.from(view.data),page)
      if(view.offset)await action("page","-1")
    }
    await work.open({uri:target.uri,line:2,view:"text"})
    assert.equal(view.focusAt,second)
    assert.ok(view.text().value.includes("下一行"))
    assert.deepEqual(view.positions,[second])
    await action("page","-1")
    assert.equal(view.offset+view.data.length,second)
    await action("page","1")
    assert.equal(view.offset,second)
    work.tab="analysis"
    assert.equal(view.data.length,0)
    work.tab="file"
    view.sync()
    await nextTurn()
    assert.equal(view.offset,second)
    assert.ok(view.text().value.includes("下一行"))
  }
}

{
  const internal=Buffer.from("a".repeat(4096)+"\ufeff北\n南")
  const file=node("BOM.txt",internal.length)
  const work=bench([file],{locate:async()=>({encoding:"utf-8",offset:0}),
    window:async(_uri,start,length)=>internal.subarray(start,start+length)})
  await work.open({uri:file.uri})
  await work.viewer.act("viewer-page","1",{},{})
  assert.ok(work.viewer.text().value.includes("\ufeff北"))
  assert.deepEqual(work.viewer.positions,[4096,4103])
}

{
  const a=node("slow.raw",2),b=node("new.raw",1)
  const work=bench([a,b],{window:async()=>new Uint8Array([8])})
  let finish
  work.app.file=uri=>uri===a.uri?new Promise(done=>{finish=done}):Promise.resolve(b)
  const first=work.open({uri:a.uri})
  await work.open({uri:b.uri})
  finish(a)
  assert.equal(await first,false)
  assert.equal(work.currentUri,b.uri)
  const stale=work.open({uri:a.uri})
  work.leave()
  finish(a)
  assert.equal(await stale,false)
  assert.equal(work.currentUri,b.uri)
}

{
  const slow=node("old.raw",1),fast=node("new.raw",1)
  let finishBytes,finishFacts,bytesSignal,factsSignal
  const work=bench([slow,fast],{
    window:async(uri,_offset,_length,signal)=>{
      if(uri===fast.uri)return new Uint8Array([0x17])
      bytesSignal=signal
      return new Promise(done=>{finishBytes=done})
    },
    page:async(_method,{uri},_limit,signal)=>{
      if(uri===fast.uri)return {items:[{uri}]}
      factsSignal=signal
      return new Promise(done=>{finishFacts=done})
    }
  })
  const pending=work.open({uri:slow.uri})
  await nextTurn()
  await work.open({uri:fast.uri})
  assert.ok(bytesSignal.aborted&&factsSignal.aborted)
  finishBytes(new Uint8Array([0x99]))
  finishFacts({items:[{uri:slow.uri}]})
  assert.equal(await pending,false)
  assert.equal(work.viewer.data[0],0x17)
  assert.equal(work.viewer.facts[0].uri,fast.uri)
}

{
  const file=node("still.png",50,"png")
  const revoked=[]
  URL.revokeObjectURL=url=>revoked.push(url)
  let finish,signal,search
  const work=bench([file],{
    image:async (_uri,_kind,cancel)=>new Promise(done=>{signal=cancel;finish=done}),
    page:async (_method,_args,_cap,cancel)=>{search=cancel;return {items:[]}}
  })
  const pending=work.open({uri:file.uri})
  await nextTurn()
  await work.act("viewer-close",file.uri,{},{})
  assert.equal(signal.aborted,true)
  assert.equal(search.aborted,true)
  finish("blob:delayed")
  assert.equal(await pending,false)
  assert.equal(work.viewer.uri,"")
  assert.equal(work.viewer.image,"")
  assert.deepEqual(revoked,["blob:delayed"])
  let count=0
  work.app.api.image=async()=>"blob:"+(++count)
  await work.open({uri:file.uri})
  work.tab="analysis"
  assert.equal(work.viewer.image,"")
  work.tab="file"
  work.viewer.sync()
  await nextTurn()
  assert.equal(work.viewer.image,"blob:2")
  work.leave()
  assert.deepEqual(revoked,["blob:delayed","blob:1","blob:2"])
  work.app.humans=[{id:"h1",uris:[file.uri]}]
  work.humanId="h1"
  work.tab="human"
  await work.photos()
  assert.equal(work.pictures.get(file.uri),"blob:3")
  work.tab="analysis"
  assert.equal(work.pictures.size,0)
  assert.equal(revoked.at(-1),"blob:3")
}

{
  const client=new Client("synthetic")
  for(const start of [
    s=>client.locate("a",3,s),s=>client.image("a","png",s),s=>client.window("a",0,4096,s),
    s=>client.page("analysis.search",{},32,s)
  ]){
    const cancel=new AbortController()
    window.__TAURI__={core:{invoke:async()=>{cancel.abort();return {}}}}
    await assert.rejects(start(cancel.signal),{name:"AbortError"})
  }
}
