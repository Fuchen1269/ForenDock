import { createRequire } from "node:module"
import { readFileSync, mkdirSync } from "node:fs"
import assert from "node:assert/strict"
import { exercise } from "./ui_actions.mjs"

const require=createRequire(import.meta.url)
const {chromium}=require(process.env.FDOCK_PLAYWRIGHT)
const browser=await chromium.launch({executablePath:process.env.FDOCK_CHROMIUM,headless:true,
  args:["--disable-background-networking","--disable-sync","--disable-component-update","--no-first-run"]})
const context=await browser.newContext({viewport:{width:1440,height:920},locale:"zh-CN",serviceWorkers:"block"})
const page=await context.newPage()
const errors=[]
const address=readFileSync(0,"utf8").trim()
const origin=new URL(address).origin
page.setDefaultTimeout(6500)
await context.route("**/*",route=>{
  const u=new URL(route.request().url())
  if(u.origin===origin||u.protocol==="blob:") return route.continue()
  errors.push("External request blocked")
  return route.abort()
})
page.on("pageerror",e=>errors.push(e.message))
page.on("response",async res=>{
  if(res.status()<400)return
  const req=res.request()
  const method=req.postDataJSON()?.method||new URL(res.url()).pathname
  const reply=await res.json().catch(()=>({}))
  console.error("UI request",res.status(),method,reply.message)
})
page.on("console",e=>{if(e.type()==="error")errors.push(e.text().replaceAll(address,origin))})
const wait=ms=>page.waitForTimeout(ms)
const el=s=>page.locator(s)
const shot=async name=>{
  if(process.env.FDOCK_SHOTS!=="1")return
  mkdirSync("test-results",{recursive:true})
  await page.screenshot({path:"test-results/"+name+".png",animations:"disabled"})
}
const act=(name,id)=>el('[data-act="'+name+'"]'+(id===undefined?"":'[data-id="'+id+'"]')+':visible').first().click()
const nav=key=>el('#rail .rail-btn[data-id="'+key+'"]').click()
try{
  await page.goto(address)
  await el("#page-projects .project-row").first().waitFor()
  await shot("01-hub")
  await act("demo")
  await el("#page-bench .finding").first().waitFor()
  await wait(500)
  await shot("02-bench")
  for(const [i,key] of ["process","lab","questions","evidence","settings"].entries()){
    await nav(key)
    await wait(230)
    await shot("0"+(i+3)+"-"+key)
  }
  if(process.env.FDOCK_SURVEY!=="1")await exercise({page,el,nav,act,shot,wait})
  assert.deepEqual(errors,[])
  console.log("Chromium · project demo and seven pages OK")
}catch(e) {
  console.error(String(e).replaceAll(address,origin),errors)
  console.error((await el("body").innerText()).slice(-550))
  await shot("error")
  process.exitCode=1
}finally{
  await browser.close()
}
