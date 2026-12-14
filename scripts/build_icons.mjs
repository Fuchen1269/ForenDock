// Compile the application's own SVG into native containers. Optional maintenance command.
// Checked-in outputs keep normal builds independent of an installed browser or icon editor.
import {createRequire} from "node:module"
import {mkdirSync, readFileSync, writeFileSync} from "node:fs"
import {fileURLToPath} from "node:url"
import {join} from "node:path"

const require=createRequire(import.meta.url)
const {chromium}=require(process.env.FDOCK_PLAYWRIGHT)
const root=fileURLToPath(new URL("../apps/desktop/",import.meta.url))
const output=join(root,"src-tauri/host/icons")
const svg=readFileSync(join(root,"static/brand.svg"),"utf8")
const browser=await chromium.launch({executablePath:process.env.FDOCK_CHROMIUM,headless:true,
  args:["--disable-background-networking","--disable-sync","--disable-component-update","--no-first-run"]})
function chunk(id,data) {
  const header=Buffer.alloc(8)
  header.write(id)
  header.writeUInt32BE(data.length+8,4)
  return Buffer.concat([header,data])
}
try {
  const page=await browser.newPage()
  await page.route("**/*",route=>route.abort())
  const png=await page.evaluate(source=>{
    const svg=new DOMParser().parseFromString(source,"image/svg+xml")
    const paths=Array.from(svg.querySelectorAll("path"),p=>[new Path2D(p.getAttribute("d")),p.getAttribute("fill")])
    const sizes=[16,32,64,128,256,512,1024]
    return sizes.map(size=>{
      const canvas=document.createElement("canvas")
      canvas.width=canvas.height=size
      const ctx=canvas.getContext("2d")
      ctx.scale(size/128,size/128)
      ctx.fillStyle="#152B35"
      ctx.beginPath()
      ctx.roundRect(9,9,110,110,25)
      ctx.fill()
      ctx.translate(25,22)
      ctx.scale(1.5,1.5)
      for(const [path,color] of paths){
        ctx.fillStyle=color
        ctx.fill(path)
      }
      return canvas.toDataURL().split(",")[1]
    })
  },svg)
  const images=png.map(payload=>Buffer.from(payload,"base64"))
  const icon=images[4]
  const tags=["icp4","icp5","icp6","ic07","ic08","ic09","ic10"]
  const icns=chunk("icns",Buffer.concat(tags.map((tag,i)=>chunk(tag,images[i]))))
  // ICO directory with a single PNG-compressed 256×256 RGBA image.
  const header=Buffer.alloc(22)
  header.writeUInt16LE(1,2)
  header.writeUInt16LE(1,4)
  header.writeUInt16LE(1,10)
  header.writeUInt16LE(32,12)
  header.writeUInt32LE(icon.length,14)
  header.writeUInt32LE(header.length,18)
  mkdirSync(output,{recursive:true})
  for(const [name,data] of Object.entries({png:icon,ico:Buffer.concat([header,icon]),icns}))
    writeFileSync(join(output,"icon."+name),data)
} finally {
  await browser.close()
}
