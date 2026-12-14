import { execFileSync } from "node:child_process"
import { createHash } from "node:crypto"
import { existsSync, readdirSync, readFileSync, copyFileSync, mkdirSync, writeFileSync, lstatSync, mkdtempSync, renameSync, rmSync } from "node:fs"
import { homedir } from "node:os"
import { join, delimiter, dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const root = dirname(fileURLToPath(import.meta.url))
process.chdir(root)
const cache = join(process.env.npm_config_cache || join(homedir(), ".npm"), "_npx")
const packages = [join(root, "node_modules/typescript"),
  ...(existsSync(cache) ? readdirSync(cache).map(id => join(cache, id, "node_modules/typescript")) : [])]
const present = packages.filter(p => existsSync(join(p, "bin/tsc")) && existsSync(join(p,"package.json")))
const version = p => JSON.parse(readFileSync(join(p, "package.json"), "utf8")).version
const local = present.find(p => version(p)==="5.9.3") ?? present.find(p => /^5\.[6-9]\./.test(version(p)))
const path = (process.env.PATH ?? "").split(delimiter).map(dir => join(dir, "tsc")).find(p => existsSync(p))
const tsc = process.env.TSC || (local && join(local,"bin/tsc")) || path
if (!tsc) throw new Error("未找到现有 TypeScript 编译器。用 TSC 指向本机 tsc，不自动安装依赖。")
const check = process.argv.includes("--check")
const bin = readFileSync(tsc).subarray(0,128).toString().includes("node") ? process.execPath : tsc
const args = bin === process.execPath ? [tsc] : []
const run = more => execFileSync(bin,[...args,...more],{stdio:"inherit",shell:false,timeout:90000})
if (existsSync("dist") && lstatSync("dist").isSymbolicLink()) throw new Error("构建目录不可为链接")
run(["--version"])
const assets=["index.html","desktop.css","brand.svg","scene.svg"]
const js = readdirSync("src").filter(f=>f.endsWith(".ts")).map(f=>f.replace(/\.ts$/,".js"))
const files = [...assets,...js]
if(check) run(["--project", "tsconfig.json", "--noEmit"])
else {
  const stage=mkdtempSync(join(root,".bundle-"))
  try {
    run(["--project", "tsconfig.json", "--outDir", stage])
    for (const f of assets) copyFileSync(join("static",f),join(stage,f))
    const sums={}
    for (const f of files) {
      const data=readFileSync(resolve(stage,f))
      if (!data.length) throw new Error("构建产物为空 "+f)
      sums[f]=createHash("sha256").update(data).digest("hex")
      if (f.endsWith(".js")) {
        for (const hit of data.toString().matchAll(/^\s*import\s+(?:.*?\s+from\s+)?["'](.+?)["']/gm)) {
          if (!hit[1].startsWith("./") || !files.includes(hit[1].slice(2))) throw new Error("未解析的导入 "+hit[1])
        }
      }
    }
    const inputs=["tsconfig.json","build.mjs",...assets.map(f=>"static/"+f),...js.map(f=>"src/"+f.slice(0,-2)+"ts")]
    const sources=Object.fromEntries(inputs.map(f=>[f,createHash("sha256").update(readFileSync(f)).digest("hex")]))
    writeFileSync(join(stage,"inputs.json"),JSON.stringify(sources,null,2)+"\n")
    writeFileSync(join(stage,"manifest.json"),JSON.stringify(sums,null,2)+"\n")
    mkdirSync("dist",{recursive:true})
    // Publish from a fresh build. Renaming replaces old directory entries without following them.
    for (const f of [...files,"inputs.json","manifest.json"]) renameSync(join(stage,f),join("dist",f))
    console.log("ForenDock · "+files.length+" verified local assets")
  } finally {
    rmSync(stage,{recursive:true,force:true})
  }
}
