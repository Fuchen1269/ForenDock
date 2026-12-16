import type {Track, VfsNode} from "./protocol.js"

export class Markup {
  readonly value:string
  constructor(text:string) { this.value=text }
}
function escape(value:unknown):string {
  if(value instanceof Markup) return value.value
  if(Array.isArray(value)) return value.map(escape).join("")
  if(value===null||value===undefined||value===false) return ""
  return String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;")
    .replaceAll('"',"&quot;").replaceAll("'","&#39;")
}
export function h(parts:TemplateStringsArray,...items:unknown[]):Markup {
  return new Markup(parts.reduce((out,s,n)=>out+escape(items[n-1])+s))
}
export function put(el:Element, content:Markup) { el.innerHTML=content.value }
export function $<T extends HTMLElement=HTMLElement>(selector:string, parent:ParentNode=document):T {
  const el=parent.querySelector<T>(selector)
  if(!el) throw new Error("找不到页面元素 "+selector)
  return el
}

const paths:Record<string,string>={
  projects:"M3 7V5a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v2M4 20h15l3-10H5L2 20h2z",
  process:"M2 12h5l3-9 4 18 3-9h5",
  bench:"M3 4h18v14H3zM8 21h8M12 18v3M8 5v12M9 10h11",
  lab:"M12 2 2 7v10l10 5 10-5V7L12 2Zm0 10L2 7m10 5 10-5m-10 5v10M7 4.5l10 5",
  questions:"M6 4h12a2 2 0 0 1 2 2v14H4V6a2 2 0 0 1 2-2zM8 2h8v5H8zM8 13l3 3 5-5",
  evidence:"M11 7 14 4a5 5 0 0 1 7 7l-3 3M13 17l-3 3a5 5 0 0 1-7-7l3-3M8 16l8-8",
  settings:"M9 4 10 2h4l1 2 2 1 2-.2 2 3.4-1.5 2v3.6l1.5 2-2 3.4-2-.2-2 1-1 2h-4l-1-2-2-1-2 .2-2-3.4 1.5-2v-3.6L3 8.2l2-3.4L7 5zM16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
  plus:"M12 5v14M5 12h14", close:"M6 6l12 12M18 6 6 18", down:"m6 9 6 6 6-6", chevron:"m9 6 6 6-6 6",
  arrow:"M4 12h16m-7-7 7 7-7 7", back:"M20 12H4m7-7-7 7 7 7", go:"M6 18 18 6M8 6h10v10",
  more:"M4 12h.1m7.9 0h.1m7.9 0h.1", search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6",
  upload:"M4 15v5h16v-5M12 16V3m-6 6 6-6 6 6", export:"M4 16v4h16v-4M12 3v13m-6-6 6 6 6-6",
  copy:"M9 9h11v12H9zM5 16H3V3h12v2", pin:"M15 3l6 6-3 1-5 5-1 4-7-7 4-1 5-5zM8 16l-6 6",
  check:"m4 12 5 5L20 6", warn:"M12 3 2 21h20L12 3Zm0 6v5m0 3v.4", locked:"M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3",
  refresh:"M20 9a8 8 0 1 0-1 8m1-13v6h-6", folder:"M2 6V4h7l3 3h10v13H2z", mail:"M3 5h18v14H3zM3 5l9 7 9-7",
  file:"M5 2h9l5 5v15H5zM13 2v6h6M9 13h6m-6 4h6", db:"M4 6c0-4 16-4 16 0s-16 4-16 0v12c0 4 16 4 16 0V6M4 12c0 4 16 4 16 0",
  image:"M3 4h18v16H3zM3 17l5-5 4 4 3-3 6 6M15 9a1.4 1.4 0 1 0 2.8 0 1.4 1.4 0 1 0-2.8 0",
  archive:"M3 4h18v4H3zM5 9v11h14V9m-9 4h4", trash:"M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v6m4-6v6",
  edit:"M4 20l1-5L17 3l4 4L9 19l-5 1ZM14 6l4 4", open:"M14 4h6v6M20 4 9 15M10 5H4v15h15v-6",
  eye:"M2 12q10-15 20 0-10 15-20 0Zm13 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2",
  play:"M7 4v16l13-8L7 4Z", stop:"M5 5h14v14H5z", list:"M8 6h13M8 12h13M8 18h13M3 6h.5M3 12h.5M3 18h.5",
  computer:"M2 4h20v13H2zM8 21h8M12 17v4", mobile:"M6 2h12v20H6zM11 18h2", server:"M3 3h18v7H3zM3 14h18v7H3zM7 6.5h.5M7 17.5h.5",
  binary_program:"M8 7l-5 5 5 5m8-10 5 5-5 5M14 4l-4 16", network_pcap:"M9 2h6v6H9zM2 16h6v6H2zM16 16h6v6h-6zM5 16v-4h14v4M12 8v4",
  iov_can:"M3 18V10l3-6h12l3 6v8H3Zm0-8h18M6 14h2m8 0h2M6 18v2m12-2v2",
  ai_forensics:"M3 9V4h6m6 0h6v5M3 15v5h6m6 0h6v-5M7 12h10m-5-4v8",
  terminal:"M3 4h18v16H3zM7 9l3 3-3 3m6 0h4", send:"M3 11 21 3l-7 18-3-8-8-2Zm8 2L21 3",
  book:"M12 6Q6 2 2 5v14q5-3 10 1 5-4 10-1V5q-4-3-10 1Zm0 0v14",
  tools:"M14 3a6 6 0 0 0-5 8l-7 7 4 4 7-7a6 6 0 0 0 8-7l-5 4-4-4 4-5z",
  target:"M12 2v5m0 10v5M2 12h5m10 0h5M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0",
  hash:"M5 9h15M4 15h15M10 4 7 20M17 4l-3 16", shield:"M12 2 3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6",
  layers:"m12 3 10 5-10 5L2 8l10-5ZM2 12l10 5 10-5M2 16l10 5 10-5",
}
export const icon=(name:string,size=16)=>h`<svg class="ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${name==="more"?3.4:1.7}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]??paths.file}"/></svg>`
export const trackName:Record<Track,string>={computer:"计算机",mobile:"手机",server:"服务器",binary_program:"程序分析",network_pcap:"网络流量",iov_can:"车联网",ai_forensics:"AI 鉴伪"}
export const hosts:Record<string,string>={codex:"Codex CLI","claude-code":"Claude Code",opencode:"OpenCode",pi:"Pi"}
export const statuses:Record<string,string>={REVIEW:"待复核",OPEN:"待答",SUBMITTED:"已提交",STALE:"已过期 · 待复核",WAITING_HUMAN:"待协查",SUCCEEDED:"已完成",RUNNING:"处理中",QUEUED:"队列中",PAUSED:"已暂停",CANCELLED:"已取消",FAILED:"失败",RESOLVED:"已回复",pending:"待复核",reviewed:"已复核",deferred:"已暂缓",missing:"未安装",detected:"已发现",ready:"就绪",unverified:"未验证",unavailable:"不可用",timeout:"超时",planned:"已规划",preview:"预演中"}
export const tone=(status:string)=>["SUBMITTED","SUCCEEDED","ready","RESOLVED","reviewed","preview"].includes(status)?"green":status==="FAILED"?"red":["STALE","WAITING_HUMAN","pending","timeout","unverified"].includes(status)?"amber":["RUNNING","detected"].includes(status)?"blue":""
export const badge=(text:unknown,color="")=>h`<span class="badge ${color}">${text}</span>`
export const stateBadge=(s:string)=>badge(statuses[s]??s,tone(s))
export const button=(act:string,label:string,symbol="",id="",style="")=>h`<button type="button" class="btn ${style}" data-act="${act}" data-id="${id}">${symbol&&icon(symbol)}${label}</button>`
export const ib=(act:string,title:string,symbol:string,id="",cls="")=>h`<button type="button" title="${title}" aria-label="${title}" class="ib ${cls}" data-act="${act}" data-id="${id}">${icon(symbol,17)}</button>`
export const submit=(label:string,symbol="",cls="primary")=>h`<button type="submit" class="btn ${cls}">${symbol&&icon(symbol)}${label}</button>`
export const empty=(title:string,body:string|Markup="",symbol="layers")=>h`<div class="empty">${icon(symbol,27)}<strong>${title}</strong>${body&&h`<div>${body}</div>`}</div>`
export const heading=(title:string,desc:string,cta?:Markup)=>h`<header class="heading"><div><h1>${title}</h1><p>${desc}</p></div><div class="row">${cta}</div></header>`
export const option=(v:string,label:string,match?:string)=>h`<option value="${v}" ${match===v&&"selected"}>${label}</option>`
export const options=(obj:Record<string,string>,match?:string)=>Object.entries(obj).map(([k,v])=>option(k,v,match))
export const fileOpts=(nodes:VfsNode[],uri?:string)=>nodes.map(n=>option(n.uri,(n.area==="derived"?"派生 / ":"")+(n.relative||n.name),uri))
export const field=(label:string,name:string,value:unknown="",placeholder="",extra:Markup=h``)=>h`<label>${label}<input autocomplete="off" name="${name}" value="${value}" placeholder="${placeholder}" ${extra}></label>`
export const size=(n:number)=>n<1024?n+" B":n<2**20?(n/1024).toFixed(1)+" KB":n<2**30?(n/2**20).toFixed(2)+" MB":(n/2**30).toFixed(2)+" GB"
export const pretty=(obj:unknown)=>JSON.stringify(obj,null,2)
export const needsEscapes=(s?:string)=>!!s&&/[\u0000-\u001f\u007f]/u.test(s)
export const queryText=(s?:string)=>needsEscapes(s)?JSON.stringify(s):s
export const evidenceText=(s:string)=>/[\u0000-\u0008\u000b-\u001f\u007f]/u.test(s)?JSON.stringify(s):s
export function searchLiteral(value:string,asJson?:string){
  if(!asJson)return value
  try{
    const text:unknown=JSON.parse(value)
    if(typeof text==="string"&&!/\p{Cs}/u.test(text))return text
  }catch(error){if(!(error instanceof SyntaxError))throw error}
  throw new Error('请输入带双引号的 JSON 字符串，例如 "一\\u0000二"')
}
export const literalToggle=(checked?:boolean)=>h`<label class="check" title='按 JSON 字符串解读检索词，例如 "一\\u0000二"'>
  <input type="checkbox" name="escaped" ${checked&&"checked"}>检索词用 JSON 转义</label>`
export const short=(v:string,n=16)=>v.length<=n?v:v.slice(0,n-1)+"…"
export const fileIcon=(k:string)=>k==="sqlite"?"db":["jpeg","png","gif","bmp"].includes(k)?"image":["pcap","pcapng"].includes(k)?"network_pcap":["zip","tar","apk","gzip"].includes(k)?"archive":["raw","vmdk","qcow2"].includes(k)?"lab":"file"
export const time=(iso:string)=>iso?new Date(iso).toLocaleString("zh-CN",{hour12:false,month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}):"—"
export const message=(e:unknown)=>e instanceof Error?e.message:String(e)
export function object(value:string):Record<string,unknown> {
  const data=JSON.parse(value||"{}")
  if (!data || Array.isArray(data) || typeof data!=="object") throw new Error("请使用 JSON 对象")
  return data
}
export function rows(columns:string[],data:unknown[][],action="",offset=0) {
  return h`<div class="tablewrap"><table><thead><tr>${columns.map(c=>h`<th>${c}</th>`)}</tr></thead><tbody>${data.map((r,i)=>h`<tr data-row="${action}" data-index="${i+offset}">${r.map(c=>h`<td>${c===null?h`<i>NULL</i>`:c}</td>`)}</tr>`)}</tbody></table></div>`
}
export function toast(text:string,error=false){
  const box=document.createElement("div")
  box.className="toast"+(error?" bad":"")
  put(box,h`${icon(error?"warn":"check")}<span>${text}</span>`)
  $("#toast").replaceChildren(box)
  setTimeout(()=>box.remove(),error?6800:2400)
}
export function modal(title:string,content:Markup,wide=false) {
  const target=$<HTMLDialogElement>("#modal")
  target.className=wide?"wide":""
  put(target,h`<header><h2 id="modal-title">${title}</h2>${ib("close-modal","关闭","close")}</header><section>${content}</section>`)
  if(!target.open) target.showModal()
  target.querySelector<HTMLInputElement>("[autofocus]")?.focus()
}
export function closeModal() {
  const target=$<HTMLDialogElement>("#modal")
  target.close()
  target.replaceChildren()
}
export function popup(content:Markup,x:number,y:number) {
  const target=$("#popup")
  put(target,content)
  target.hidden=false
  target.style.left=Math.max(6,Math.min(x,innerWidth-target.offsetWidth-8))+"px"
  target.style.top=Math.max(6,Math.min(y,innerHeight-target.offsetHeight-8))+"px"
}
export function hidePopup(){ $("#popup").hidden=true }
export async function copy(value:string) {
  try {await navigator.clipboard.writeText(value)} catch {
    const input=document.createElement("textarea")
    input.className="copy-input"
    input.value=value
    ;(document.querySelector("dialog[open]")||document.body).append(input)
    input.select()
    const ok=document.execCommand("copy")
    input.remove()
    if(!ok) throw new Error("剪贴板不可用，请手动复制")
  }
  toast("已复制")
}
