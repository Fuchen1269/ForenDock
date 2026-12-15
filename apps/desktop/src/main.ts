import {active,connect,pages} from "./desk.js"
import type {Values,Route} from "./desk.js"
import {hidePopup,message,toast,$} from "./ui.js"

async function run(action:string,id="",values:Values={},el:HTMLElement=document.body) {
  if(action==="reconnect") {await connect();return}
  const app=active
  if(!app) return
  const button=el instanceof HTMLButtonElement?el:null
  if(button?.disabled) return
  if(button) button.disabled=true
  try { await app.action(action,id,values,el) }
  catch(e) {
    if(app===active) {
      const msg=message(e)
      const dialog=document.querySelector("dialog[open]")
      if(dialog){
        let error=dialog.querySelector(".form-error")
        if(!error){error=document.createElement("div");error.className="form-error";dialog.appendChild(error)}
        error.textContent=msg
      }else toast(msg,true)
    }
  }finally{if(button)button.disabled=false}
}
document.addEventListener("click",e=>{
  const target=e.target
  if(!(target instanceof Element))return
  const el=target.closest<HTMLElement>("[data-act]")
  hidePopup()
  if(el) void run(el.dataset.act!,el.dataset.id||"",{},el)
  if(target instanceof HTMLDialogElement) {
    const box=target.getBoundingClientRect()
    if(e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom)target.close()
  }
})
document.addEventListener("close",e=>{
  if(e.target instanceof HTMLDialogElement&&!e.target.open)e.target.replaceChildren()
},true)
document.addEventListener("submit",e=>{
  const form=e.target
  if(!(form instanceof HTMLFormElement))return
  e.preventDefault()
  if(!form.dataset.form) return
  const values=Object.fromEntries(new FormData(form).entries()) as Values
  const submitter=e.submitter as HTMLButtonElement|null
  void run(submitter?.dataset.submit||form.dataset.form,form.dataset.id||"",values,submitter||form)
})
document.addEventListener("change",e=>{
  const el=e.target as HTMLInputElement
  if(el.dataset.change) void run(el.dataset.change,el.type==="checkbox"?String(el.checked):el.value,{},el)
})
document.addEventListener("input",e=>{
  const el=e.target as HTMLInputElement
  const form=el.closest<HTMLFormElement>("form[data-draft]")
  if(form) active?.questionsPage.capture(form)
  if(el.dataset.input) void run(el.dataset.input,el.value,{},el)
})
document.addEventListener("contextmenu",e=>{
  if(!active || !(e.target instanceof Element)) return
  const el=e.target.closest<HTMLElement>("[data-ref],[data-row]")
  if(!el) return
  if(el.dataset.ref){
    const uri=el.dataset.ref
    e.preventDefault()
    active.menu({uri,text:active.name(uri)},e.clientX,e.clientY)
  } else if(el.dataset.row){
    e.preventDefault()
    active.work.rowMenu(el.dataset.row,Number(el.dataset.index),e.clientX,e.clientY)
  }
})
document.addEventListener("keydown",e=>{
  if(e.key==="Escape")hidePopup()
  if($("#modal").hasAttribute("open"))return
  if(active&&!e.isComposing&&!e.altKey&&!e.shiftKey&&!e.ctrlKey&&!e.metaKey&&
     e.target instanceof HTMLInputElement&&e.target.id==="command"&&["ArrowUp","ArrowDown"].includes(e.key)){
    e.preventDefault()
    active.work.terminal.recall(e.target,e.key==="ArrowUp"?-1:1)
    return
  }
  if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="k"){e.preventDefault();void run("search")}
  if(e.altKey&&/^Digit[1-7]$/.test(e.code)){
    e.preventDefault()
    void run("nav",Object.keys(pages)[Number(e.code.at(-1))-1] as Route)
  }
})
window.addEventListener("unhandledrejection",e=>toast(message(e.reason),true))
void connect()
