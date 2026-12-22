// Build the standalone P3 field-led prototype without touching the original prototype.
import { build } from 'esbuild'
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
process.chdir(fileURLToPath(new URL('.',import.meta.url)))
const { outputFiles } = await build({
  absWorkingDir:process.cwd(),
  entryPoints:['studio-v2.jsx'], bundle:true, write:false, minify:true, charset:'utf8',
  define:{'process.env.NODE_ENV':'"production"'}
})
writeFileSync('Anylo-P3-v2.html', '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Anylo · 输入工作台 | P3 原型 v2</title><style>'+readFileSync('studio-v2.css','utf8')+'</style></head><body><div id="root"></div><script>'+outputFiles[0].text.replace(/<\/script/gi,'<\\/script')+'</script></body></html>')

