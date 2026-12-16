import type {Desk} from "./desk.js"
import type {MediaLocation,MediaProfile} from "./api.js"
import {button,h} from "./ui.js"

// Only the selected frames are read from the Rust data plane. A long interval has adjacent windows.
export class Clip {
  private context?:AudioContext
  private raw?:ArrayBuffer
  private from=0
  private until=0
  private at=0
  private frames=0
  private profile?:MediaProfile
  private plot=""
  private error=""
  private uri=""
  constructor(private app:Desk){}
  stop(){
    const context=this.context
    this.context=undefined
    if(context)void context.close().catch(()=>{})
  }
  clear(){
    this.stop()
    this.raw=this.view=this.profile=undefined
    this.uri=this.error=this.plot=""
    this.from=this.until=this.at=this.frames=0
  }
  private sample(i:number,channel:number){
    const p=this.profile!
    const bytes=p.bits!/8
    const view=this.view!
    const at=i*p.alignment!+channel*bytes
    if(p.codec===3){
      const v=bytes===4?view.getFloat32(at,true):view.getFloat64(at,true)
      return Number.isFinite(v)?Math.max(-1,Math.min(1,v)):0
    }
    if(bytes===1)return (view.getUint8(at)-128)/128
    if(bytes===2)return view.getInt16(at,true)/32768
    if(bytes===3)return ((view.getUint16(at,true)|view.getInt8(at+2)<<16)/8388608)
    return view.getInt32(at,true)/2147483648
  }
  private view?:DataView
  async select(uri:string,p:MediaProfile,loc:MediaLocation|undefined,signal:AbortSignal,shift=0){
    this.stop()
    this.raw=this.view=undefined
    this.plot=this.error=""
    this.profile=p
    this.uri=uri
    if(!p.frames||!p.sample_rate||!p.alignment||!p.data_offset||!p.channels||!p.bits)return
    const window=Math.min(p.sample_rate*12,Math.floor(8*1024**2/p.alignment))
    this.from=loc?.first_frame??0
    this.until=loc?.end_frame??p.frames
    this.at=shift?Math.max(this.from,this.at+shift*window):this.from
    this.frames=Math.min(this.until-this.at,window)
    if(this.frames<=0||p.channels>32||!Number.isSafeInteger(this.frames*p.alignment))
      throw new Error("所选录音范围无效或超出本地播放能力")
    const start=p.data_offset+this.at*p.alignment
    const bytes=this.frames*p.alignment
    const data=new Uint8Array(bytes)
    for(let i=0;i<bytes;i+=65536){
      signal.throwIfAborted()
      const count=Math.min(65536,bytes-i)
      const chunk=await this.app.api.window(uri,start+i,Math.max(4096,count),signal)
      signal.throwIfAborted()
      if(chunk.length<count)throw new Error("音频预览窗口不完整")
      data.set(chunk.subarray(0,count),i)
    }
    this.view=new DataView(data.buffer)
    this.raw=data.buffer
    const points=Math.min(500,this.frames)
    const lines=[]
    for(let i=0;i<points;i++){
      let peak=0
      const end=Math.floor((i+1)*this.frames/points)
      for(let k=Math.floor(i*this.frames/points);k<end;k++){
        peak=Math.max(peak,Math.abs(this.sample(k,0)))
      }
      const h=Math.max(1,Math.round(peak*39))
      lines.push("M"+Math.floor(500*i/points)+" "+(40-h)+"v"+(2*h))
    }
    this.plot=lines.join("")
  }
  async play(){
    if(this.context){this.stop();this.app.paint();return}
    const p=this.profile
    if(!p?.sample_rate||!this.raw||!p.channels||!this.uri)return
    const ctx=new AudioContext()
    this.context=ctx
    try{
      const audio=ctx.createBuffer(p.channels,this.frames,p.sample_rate)
      for(let c=0;c<p.channels;c++){
        const channel=audio.getChannelData(c)
        for(let i=0;i<this.frames;i++)channel[i]=this.sample(i,c)
      }
      const source=ctx.createBufferSource()
      source.buffer=audio
      source.connect(ctx.destination)
      source.onended=()=>{if(ctx===this.context){this.stop();this.app.paint()}}
      await ctx.resume()
      if(ctx!==this.context)return
      source.start()
    }catch{
      if(ctx!==this.context)return
      this.stop()
      this.error="系统不支持该采样率或声道数，请核对原始数据区间。"
    }
    this.app.paint()
  }
  render(){
    const p=this.profile
    if(!this.raw||!p?.sample_rate)return h``
    return h`<div class="media-clip">
      <div class="row">
        ${button("media-play",this.context?"停止":"播放",this.context?"stop":"play","","small tinted")}
        <small>采样帧 [${this.at}, ${this.at+this.frames}) · ${p.sample_rate} Hz · ${p.channels} 声道</small>
        <span class="spacer"></span>
        ${this.from<this.at&&button("media-prev-clip","上一段","back","","small")}
        ${this.until>this.at+this.frames&&button("media-next-clip","下一段","arrow","","small")}
      </div>
      <svg viewBox="0 0 500 80" role="img" aria-label="第一声道幅度 · 当前预览区间" preserveAspectRatio="none">
        <path d="${this.plot}" stroke="currentColor" stroke-width="1.2"/>
      </svg>
      ${this.error&&h`<small>${this.error}</small>`}
    </div>`
  }
}
