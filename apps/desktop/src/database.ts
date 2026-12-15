import type {Desk,Values} from "./desk.js"
import type {TablePage} from "./api.js"
import {h,button,ib,empty,option,options,fileOpts,submit,rows,icon,field,message,toast,object} from "./ui.js"

export class DatabasePane {
  app:Desk
  uri=""
  table=""
  line=0
  offset=0
  tables:string[]=[]
  view="page"
  page?:TablePage
  result?:{columns:string[],rows:(string|number|null)[][],proof:string}
  error=""
  private revision=0
  private previous:number[]=[]
  constructor(app:Desk){this.app=app}
  get sources(){return this.app.files.filter(n=>n.kind==="sqlite")}
  async open(uri:string,table?:string,line?:number){
    await this.app.file(uri)
    const r=++this.revision
    const names=(await this.app.api.page("sql.schema",{uri},8192)).items
    if(r!==this.revision)return
    this.uri=uri
    this.tables=names
    if(table&&!names.includes(table)) throw new Error("表名不在本案只读清单内")
    this.table=table||(names.includes("transfers")?"transfers":names[0])||""
    this.view="page"
    this.line=line||0
    this.result=undefined
    this.previous=[]
    await this.load(Math.max(0,this.line-1))
  }
  async load(offset=0) {
    const rev=++this.revision
    this.offset=offset
    this.page=undefined
    this.error=""
    if(!this.table)return
    try{
      const page=await this.app.api.table(this.uri,this.table,offset,40)
      if(rev===this.revision)this.page=page
    }catch(e){if(rev===this.revision)this.error=message(e)}
  }
  render(){
    if(!this.sources.length)return empty("尚未登记 SQLite 数据库","导入数据库或选择从鸿蒙包中解析出的 RDB 文件。","db")
    const controls=this.tables.map(t=>option(t,t,this.table))
    return h`<div class="bench-section">
      <div class="bench-filters stack-sm">
        <div class="row"><select data-change="db-open" aria-label="数据库">${fileOpts(this.sources,this.uri)}</select>
          <select class="table-name" data-change="db-table" aria-label="数据表">${controls}</select>
          ${ib("db-hex","打开文件字节","hash",this.uri)}</div>
        <div class="row wrap-row">${Object.entries({page:"数据分页",query:"只读 SQL",money:"资金核算",restore:"删除残留"}).map(([k,t])=>button("db-mode",t,"",k,"small "+(this.view===k?"tinted":"subtle")))}
        </div>
      </div>
      <div class="bench-scroll" data-scroll="sql-${this.uri}-${this.table}-${this.view}-${this.offset}">
        ${this.view==="query"?this.sql():this.view==="money"?this.money():this.page?
          h`<div class="notice">${icon("locked")} 只读连接 · 第 ${this.page.rows.length?this.offset+1:0}–${this.offset+this.page.rows.length} 行 · 右键引用</div>
            ${this.line>0&&h`<p>定位至第 ${this.line} 行</p>`}
            ${rows(["行",...this.page.columns],this.page.rows.map((r,i)=>[this.offset+i+1===this.line?h`<mark>${this.line}</mark>`:this.offset+i+1,...r]),"sql",this.offset+1)}`:
          empty(this.error||"暂无可展示的数据表","","db")}
      </div>
      ${this.page&&this.view==="page"&&h`<div class="row file-paging">${this.offset>0&&button("db-page","上一页","back",String(this.previous.at(-1)??Math.max(0,this.offset-40)),"small")}<span class="muted">每页最多 40 行</span><span class="spacer"></span>${this.page.next!==null&&button("db-page","下一页","arrow",String(this.page.next),"small")}</div>`}
    </div>`
  }
  sql(){
    const defaults=this.table==="transfers"?
      ["SELECT count(*) AS n, fd_money(amount) AS net\nFROM transfers WHERE status = ?",'["posted"]']:
      ["SELECT count(*) AS n FROM "+'"'+this.table.replaceAll('"','""')+'"',"[]"]
    return h`<form class="stack" data-form="db-query" data-keep="sql-${this.uri}-${this.table}">
      <label>只读聚合查询<textarea id="sql-query" spellcheck="false" name="sql" rows="5" class="mono" required>${defaults[0]}</textarea></label>
      ${field("绑定参数 · JSON 数组","params",defaults[1])}
      <label>关联其他同案数据库 · JSON 别名映射<textarea name="attachments" id="sql-attachments" rows="2" class="mono" placeholder='{"aux":"vfs://…"}'>{}</textarea></label>
      <p class="note">可通过 aux.表名 连接同案其他库，最多三个别名。仅返回短聚合结果，金额列可用 fd_money 精确求和。</p>
      <div class="row">${ib("copy","复制当前 URI","copy",this.uri)}${submit("执行只读查询","play")}</div>
    </form>
    ${this.result&&h`<article class="finding"><header><h3>核算结果</h3><code>${this.result.proof}</code></header>${rows(this.result.columns,this.result.rows)}</article>`}`
  }
  money(){
    const calc=this.app.calculation
    const result=calc?.uri===this.uri && calc.result.table===this.table ? calc.result : undefined
    return h`<form data-form="db-money" class="stack" data-keep="money-${this.uri}-${this.table}">
      <div class="form-grid">
      ${field("金额列","column",this.table==="transfers"?"amount_cents":"", "整数分或十进制文本列",h`required`)}
      <label>原始单位<select name="unit">${options({cents:"分 · 整数",yuan:"元 · 十进制文本"})}</select></label>
      ${field("status 筛选值","status",this.table==="transfers"?"posted":"","留空则包含全部状态")}
      <label>当前表<input readonly value="${this.table}"></label>
      </div>
      <div class="row">${submit("精确核算","db")}<small>按分累计，避免浮点误差</small></div>
    </form>
    ${result&&h`<div class="finding"><header><h3>资金核算凭证</h3><code>${result.proof}</code></header>
      <div class="counters">${[["收入",result.income],["支出",result.expense],["净额",result.net]].map(([k,v])=>h`<div><strong>${v}</strong><span>${k} / 元</span></div>`)}</div>
      <p>共 ${result.count} 条记录 · ${result.status||"全部状态"}</p><pre class="readout">${result.sql}</pre>
      ${button("db-bind","关联凭证并答题","evidence","","primary")}</div>`}`
  }
  async act(action:string,id:string,v:Values) {
    switch(action) {
      case "db-open":this.app.work.tab="sql";await this.open(id);break
      case "db-table":this.table=id;this.line=0;this.result=undefined;this.previous=[];await this.load();break
      case "db-mode":
        if(id==="restore"){
          this.app.work.setTrack("mobile","residual",this.uri)
          await this.app.work.refresh("nav")
        }else this.view=id
        break
      case "db-hex":await this.app.jump({uri:id,view:"hex"});return
      case "db-page":
        if(Number(id)>this.offset)this.previous.push(this.offset)
        else this.previous.pop()
        await this.load(Math.max(0,Number(id)))
        break
      case "db-query":{
        const params=JSON.parse(v.params||"[]")
        if(!Array.isArray(params)) throw new Error("绑定参数应为 JSON 数组")
        this.result=await this.app.api.get("sql.query",{uri:this.uri,sql:v.sql,params,attachments:object(v.attachments)})
        break
      }
      case "db-money":{
        const uri=this.uri
        const result=await this.app.api.get("sql.finance",{uri,table:this.table,column:v.column,status:v.status||undefined,unit:v.unit})
        this.app.calculation={uri,result}
        toast("资金核算完成 · "+result.count+" 条记录")
        break
      }
      case "db-bind":{
        const q=this.app.questions.find(q=>q.rule.kind==="finance")
        if(q)this.app.qid=q.qid
        this.app.questionsPage.filter=""
        await this.app.bind({uri:this.uri,table:this.table,text:"sql.finance · "+this.table})
        return
      }
    }
    this.app.paint()
  }
}
