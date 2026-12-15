import { execFileSync } from "node:child_process"
import { createHash } from "node:crypto"
import { existsSync, readdirSync, readFileSync, copyFileSync, mkdirSync, writeFileSync, lstatSync, mkdtempSync, renameSync, rmSync } from "node:fs"
import { homedir } from "node:os"
import { join, delimiter, dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const root = dirname(fileURLToPath(import.meta.url))
process.chdir(root)
const sha256 = data => createHash("sha256").update(data).digest("hex")
const assets = ["index.html", "desktop.css", "brand.svg", "scene.svg"]
const js = readdirSync("src").filter(f => f.endsWith(".ts")).map(f => f.replace(/\.ts$/, ".js"))
const files = [...assets, ...js]
const inputs = ["tsconfig.json", "build.mjs", ...assets.map(f => "static/" + f), ...js.map(f => "src/" + f.slice(0, -2) + "ts")]

function findGlobalTsc() {
  for (const base of ["/opt/homebrew/lib/node_modules", "/usr/local/lib/node_modules"]) {
    if (!existsSync(base)) continue
    const direct = join(base, "typescript/bin/tsc")
    if (existsSync(direct)) return direct
    for (const pkg of readdirSync(base)) {
      const nested = join(base, pkg, "node_modules/.bin/tsc")
      if (existsSync(nested)) return nested
    }
  }
  return undefined
}

function prebuiltMatches() {
  if (!existsSync("dist/inputs.json") || !existsSync("dist/manifest.json") || lstatSync("dist").isSymbolicLink()) return false
  const savedInputs = JSON.parse(readFileSync("dist/inputs.json", "utf8"))
  const currentInputs = Object.fromEntries(inputs.map(f => [f, sha256(readFileSync(f))]))
  if (JSON.stringify(savedInputs) !== JSON.stringify(currentInputs)) return false
  const manifest = JSON.parse(readFileSync("dist/manifest.json", "utf8"))
  return files.every(f => existsSync(join("dist", f)) && sha256(readFileSync(join("dist", f))) === manifest[f])
}

const cache = join(process.env.npm_config_cache || join(homedir(), ".npm"), "_npx")
const packages = [join(root, "node_modules/typescript"),
  ...(existsSync(cache) ? readdirSync(cache).map(id => join(cache, id, "node_modules/typescript")) : [])]
const present = packages.filter(p => existsSync(join(p, "bin/tsc")) && existsSync(join(p, "package.json")))
const version = p => JSON.parse(readFileSync(join(p, "package.json"), "utf8")).version
const local = present.find(p => version(p) === "5.9.3") ?? present.find(p => /^(?:5\.[6-9]|[67]\.)/.test(version(p)))
const pathTsc = (process.env.PATH ?? "").split(delimiter).filter(Boolean).map(dir => join(dir, "tsc")).find(p => existsSync(p))
const tsc = process.env.TSC || (local && join(local, "bin/tsc")) || pathTsc || findGlobalTsc()
if (existsSync("dist") && lstatSync("dist").isSymbolicLink()) throw new Error("构建目录不可为链接")
const check = process.argv.includes("--check")
if (!tsc) {
  if (prebuiltMatches()) {
    console.log("ForenDock · " + files.length + " verified prebuilt local assets")
    process.exit(0)
  }
  throw new Error("未找到现有 TypeScript 编译器。用 TSC 指向本机 tsc，不自动安装依赖。")
}
const head = readFileSync(tsc).subarray(0, 128)
const isNodeScript = !head.includes(0) && head.toString().startsWith("#!") && head.toString().includes("node")
const bin = isNodeScript ? process.execPath : tsc
const args = isNodeScript ? [tsc] : []
const run = more => execFileSync(bin, [...args, ...more], { stdio: "inherit", shell: false, timeout: 90000 })
run(["--version"])
if (check) run(["--project", "tsconfig.json", "--noEmit"])
else {
  const stage = mkdtempSync(join(root, ".bundle-"))
  try {
    run(["--project", "tsconfig.json", "--outDir", stage])
    for (const f of assets) copyFileSync(join("static", f), join(stage, f))
    const sums = {}
    for (const f of files) {
      const data = readFileSync(resolve(stage, f))
      if (!data.length) throw new Error("构建产物为空 " + f)
      sums[f] = sha256(data)
      if (f.endsWith(".js")) {
        for (const hit of data.toString().matchAll(/^\s*import\s+(?:.*?\s+from\s+)?["'](.+?)["']/gm)) {
          if (!hit[1].startsWith("./") || !files.includes(hit[1].slice(2))) throw new Error("未解析的导入 " + hit[1])
        }
      }
    }
    const sources = Object.fromEntries(inputs.map(f => [f, sha256(readFileSync(f))]))
    writeFileSync(join(stage, "inputs.json"), JSON.stringify(sources, null, 2) + "\n")
    writeFileSync(join(stage, "manifest.json"), JSON.stringify(sums, null, 2) + "\n")
    mkdirSync("dist", { recursive: true })
    for (const f of [...files, "inputs.json", "manifest.json"]) renameSync(join(stage, f), join("dist", f))
    console.log("ForenDock · " + files.length + " verified local assets")
  } finally {
    rmSync(stage, { recursive: true, force: true })
  }
}
