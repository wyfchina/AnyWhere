// 独立原型：在本目录运行 node build.mjs，双击生成的 HTML 即可体验。
import { build } from 'esbuild'
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
process.chdir(fileURLToPath(new URL('.',import.meta.url)))
const { outputFiles } = await build({
  absWorkingDir:process.cwd(),
  entryPoints:['studio.jsx'], bundle:true, write:false, minify:true, charset:'utf8',
  define:{'process.env.NODE_ENV':'"production"'}
})
writeFileSync('Anylo-P3.html', '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Anylo · 数据工坊 | P3 交互原型</title><style>'+readFileSync('studio.css','utf8')+'</style></head><body><div id="root"></div><script>'+outputFiles[0].text.replace(/<\/script/gi,'<\\/script')+'</script></body></html>')
