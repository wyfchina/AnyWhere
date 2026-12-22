// 一次性交互原型。?variant=A/B/C 对比明细、矩阵和站点网络，不连接正式 API。
import React,{useState as state} from 'react'
import {createRoot} from 'react-dom/client'
import {Layers,Warehouse,Package,Truck,Boxes,ClipboardList,Undo2,Redo2,ChevronLeft,ChevronRight,Search,Plus,Table2,Grid3X3,Network,SlidersHorizontal,PanelLeft,PanelRight,Check,RotateCcw,X,Trash2,ShieldCheck,Save,FolderOpen,ArrowRight,Filter,BookOpen,Copy,AlertCircle,CheckCircle2,MapPin,Settings2,ArrowUpDown,GitBranch,ChartNoAxesCombined,Building2,FilePenLine} from 'lucide-react'
const pages=['站点','产品','运输车道','库存策略','客户订单'],icons=[Warehouse,Package,Truck,Boxes,ClipboardList]
const variants=['A','B','C'], layouts=['明细工作台','矩阵工作台','网络工作台']
const types=['(s, S)','(R, Q)','DOS'],names=['订货至上限','定量订货','覆盖天数']
const clone=structuredClone, key=JSON.stringify
const policy=(t=0,s=120,S=400,Q=100)=>({t,s,S,Q,buffer:40,days:0,rop:7,target:14,rate:12,lead:2})
const initial={base:policy(0,100,360),defaults:{0:policy(),1:policy(1,80,300,120),3:policy(2,80,360)},templates:[{name:'常规周转',p:policy()},{name:'整箱定量',p:policy(1,80,300,120)},{name:'两周覆盖',p:policy(2,80,360)}]}
initial[0]=['上海中心仓','苏州分拨仓','杭州分拨仓','南京区域仓','无锡工厂','宁波门店'].map((name,i)=>({id:i,name,code:['SH-01','SZ-02','HZ-03','NJ-04','WX-05','NB-06'][i],kind:i===4?'工厂':i===5?'客户':'配送中心',lon:[121.47,120.62,120.16,118.8,120.31,121.55][i],lat:[31.23,31.3,30.27,32.06,31.49,29.87][i]}))
initial[1]=['精密轴承','传动齿轮','液压泵','密封组件','驱动电机','控制模块'].map((name,i)=>({id:i,name,code:'SKU-10'+(i+1),weight:[1.2,4,8.5,0.5,12,2][i],box:[20,10,4,50,2,8][i]}))
initial[2]=[[4,0],[4,1],[4,3],[0,1],[0,2],[1,3],[2,5],[0,5]].map(([site,to],i)=>({id:i,site,to,mode:i%3?'整车':'零担',time:[5,2,5,3,5,6,4,6][i]}))
initial[3]=Array.from({length:24},(_,i)=>({id:i,site:Math.floor(i/6),sku:i%6,pos:[85,75,142,235,90,113,110,85,60,215,80,160][i%12],p:i%6===1?policy(1,90,360,150):i%6===2?policy(2,80,360):i%6===4?policy(0,75,260):null}))
initial[4]=Array.from({length:12},(_,i)=>({id:i,code:'SO-'+(1001+i),site:5,sku:i%6,date:'2027-01-'+String(i+10),qty:30+i*10}))
const columns=[
 [['name','站点名称'],['code','站点编码'],['kind','类型',['配送中心','工厂','客户']],['lon','经度', 'n'],['lat','纬度','n']],
 [['name','产品名称'],['code','产品编码'],['weight','单重 (kg)','n'],['box','每箱件数','n']],
 [['site','起点',0],['to','终点',0],['mode','运输方式',['整车','零担']],['time','时长 (h)','n']],
 [['site','站点',0],['sku','产品',1],['type','补货策略'],['pos','库存位置','n'],['trigger','触发点'],['goal','上限 / 批量'],['source','策略来源']],
 [['code','订单号'],['site','客户站点',0],['sku','产品',1],['date','需求日期','date'],['qty','数量 (件)','n']]
]
const lookup=(d,i,id)=>d[i].find(r=>r.id===id)
const eff=(d,r)=>r.p??d.defaults[r.site]??d.base
const source=(d,r)=>r.p?'独立配置':d.defaults[r.site]?'站点默认':'全局默认'
const round=x=>Math.round(x*100)/100
function calc(p,pos){
 let {s,S,t,Q,rate,rop,lead,target}=p
 if(t===2&&rate>0){s=Math.max(.25*s,rate*(rop+lead));S=Math.max(1.25*s,rate*(target+lead))}
 const qty=pos>s?0:t===1?Math.max(1,Math.ceil((s-pos)/Q))*Q:Math.max(0,S-pos)
 return {s:round(s),S:round(S),qty:round(qty)}
}
function value(d,r,k){
 if(k==='site'||k==='to'||k==='sku')return lookup(d,k==='sku'?1:0,r[k])?.name??'未选择'
 if(k in r)return r[k]
 const p=eff(d,r),c=calc(p,r.pos)
 return {type:types[p.t],source:source(d,r),trigger:c.s,goal:p.t===1?p.Q:c.S}[k]
}
function issue(d,i,r){
 for(const [k,l,t] of columns[i]){
  if(['type','source','trigger','goal'].includes(k))continue
  if(String(r[k]??'').trim()===''||typeof t==='number'&&!lookup(d,t,r[k]))return '请填写'+l
  if(t==='n'&&(!Number.isFinite(r[k])||(!['lon','lat','pos'].includes(k)&&r[k]<=0)))return l+'需要有效数值'
 }
 if(r.code&&d[i].some(a=>a.id!==r.id&&a.code===r.code))return '编码重复'
 if(i===0&&(Math.abs(r.lon)>180||Math.abs(r.lat)>90))return '坐标越界'
 if(i===2&&r.site===r.to)return '起点与终点不能相同'
 if(i!==3)return ''
 if(d[3].some(a=>a.id!==r.id&&a.site===r.site&&a.sku===r.sku))return '站点和产品组合重复'
 return policyError(eff(d,r))
}
function policyError(p){
 const keys=['days','buffer',...([['s','S'],['s','Q'],['rate','lead','rop','target']][p.t])]
 if(keys.some(k=>p[k]===''||!Number.isFinite(p[k])||p[k]<0))return '参数须为非负数'
 if(p.days>30||!Number.isInteger(p.days))return '检查周期应为 0 至 30 的整数'
 if(p.t===0&&p.S<p.s)return '目标上限不能小于再订货点 '+p.s
 if(p.t===1&&p.Q<=0)return '订货批量必须大于 0'
 if(p.t===2&&(p.rop<=0||p.target<p.rop))return '请检查触发与目标覆盖天数'
 return ''
}
function Btn({icon:I,label,children,...props}){return <button type="button" title={label} aria-label={label} {...props}>{I&&<I/>}{children}</button>}
function Field({label,v,set,options,unit,type='text',...props}){
 return <label><span>{label}</span><div className="input">{options?<select value={v} onChange={e=>set(e.target.value)} {...props}>{options.map(([id,l])=><option key={id} value={id}>{l}</option>)}</select>:<input type={type} value={v} step="any" onChange={e=>set(type==='number'&&e.target.value!==''?Number(e.target.value):e.target.value)} {...props}/>}{unit&&<small>{unit}</small>}</div></label>
}
function PolicyFields({p,edit}){
 const n=(k,label,unit='件')=><Field label={label} v={p[k]} type="number" unit={unit} set={v=>edit({[k]:v})}/>
 return <><Field label="补货策略" v={p.t} options={types.map((t,i)=>[i,names[i]+'   '+t])} set={t=>edit({t:+t})}/>
 <div className="pair">{p.t===2?<>{n('rop','触发覆盖','天')}{n('target','目标覆盖','天')}{n('rate','日均需求','件/天')}{n('lead','提前期','天')}</>:<>{n('s','再订货点 '+(p.t?'R':'s'))}{p.t?n('Q','订货批量 Q'):n('S','目标上限 S')}</>}</div>
 <div className="pair"><Field label="检查方式" v={p.days===0?0:1} options={[[0,'连续检查'],[1,'周期检查']]} set={v=>edit({days:+v?7:0})}/>{p.days!==0?n('days','检查周期','天'):<Field label="安全库存方法" v="0" options={[[0,'固定值']]} set={()=>{}} disabled/>}</div>
 {n('buffer','安全库存')}</>
}
function Trial({p,pos,set}){
 const {s,S,qty}=calc(p,pos),top=p.t===1?Math.max(s+p.Q,pos+qty):S
 const max=Math.max(top,s,pos,1),y=n=>112-90*n/max
 const a=y(top),b=y(s),c=y(pos)
 return <section className="trial"><h3><ChartNoAxesCombined/>单次补货试算 <small>检查时点 · 件</small></h3>
 <Field label="库存位置" v={pos} set={set} type="number" unit="件"/>
 {policyError(p)||pos===''?<p className="error">请完善试算条件</p>:<>
 <svg className="chart" viewBox="0 0 302 136" role="img" aria-label="库存变化示意">
 {[22,52,82,112].map(y=><path key={y} d={'M34 '+y+'H294'} stroke="#e9eef4"/>)}
 <path fill="#e9f1ff" d={`M36 112V${a} L119 ${b}V${a}L202 ${b}V${a}L286 ${b}V112Z`}/>
 <path stroke="#3577ed" strokeWidth="2.3" fill="none" d={`M36 ${a} L119 ${b}V${a}L202 ${b}V${a}L286 ${b}`}/>
 <path stroke="#e58c20" strokeWidth="1.4" strokeDasharray="5 4" d={'M34 '+b+'H294'}/>
 {[119,202].map(x=><circle key={x} cx={x} cy={b} r="3.5" fill="#fff" stroke="#e58c20" strokeWidth="2"/>)}
 <text x="28" y={a+4}>{round(top)}</text>{Math.abs(a-b)>14&&<text x="28" y={b+4}>{s}</text>}<text x="28" y="129">0</text><text x="294" y="129">时间</text>
 </svg>
 <div className="legend"><i/>库存示意 <i/>再订货点 {s}</div>
 <div className="result"><div>{qty?'建议补货':'无需补货'}<strong>{qty} <small>件</small></strong></div><div>{pos} {pos<=s?'≤':'>'} {s}<br/>补货后 {round(pos+qty)} 件</div></div>
 {p.t===2&&!p.rate&&<p>零需求，示例回退至静态阈值 {p.s} / {p.S}。</p>}
 </>}</section>
}
function App(){
 const [d,data]=state(initial),[saved,save]=state(initial),[past,back]=state([]),[future,forward]=state([])
 const [tab,page]=state(3),[ids,select]=state([0,0,0,0,0]),[v,variant]=state(Math.max(0,variants.indexOf(new URLSearchParams(location.search).get('variant'))))
 const [left,nav]=state(innerWidth>1000),[right,pane]=state(true),[query,search]=state({}),[sort,order]=state({}),[filter,limit]=state(''),[metric,indicator]=state('type')
 const [modal,show]=state(null),[msg,say]=state(''),[pick,mark]=state([]),[node,focus]=state(0),[editing,cell]=state(null)
 const rows=d[tab],r=lookup(d,tab,ids[tab])??rows[0],inv=tab===3,p=inv&&r?eff(d,r):null
 const dirty=key(saved)!==key(d),errors=pages.flatMap((_,i)=>d[i].filter(x=>issue(d,i,x)).map(x=>[i,x,issue(d,i,x)]))
 const other=pages.flatMap((_,i)=>d[i].filter(x=>key(x)!==key(lookup(saved,i,x.id))||i===3&&key(eff(d,x))!==key(eff(saved,x))))
 const count=other.length+pages.reduce((n,_,i)=>n+saved[i].filter(x=>!lookup(d,i,x.id)).length,0)
 function toast(s){say(s);clearTimeout(window.timer);window.timer=setTimeout(()=>say(''),2600)}
 function change(fn){const n=clone(d);fn(n);if(key(n)===key(d))return;back([...past.slice(-80),d]);forward([]);data(n)}
 function undo(){if(past.length){data(past.at(-1));forward([d,...future]);back(past.slice(0,-1));mark([])}}
 function redo(){if(future.length){back([...past,d]);data(future[0]);forward(future.slice(1));mark([])}}
 function view(i){if((i+3)%3===2)focus((tab===0?r?.id:r?.site)??0);variant((i+3)%3);pane(true);try{history.replaceState(null,'','?variant='+variants[(i+3)%3])}catch{}}
 React.useEffect(()=>{function keys(e){
  if(modal||e.target.closest('input,select,textarea,[contenteditable]'))return
  if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();view(v+(e.key==='ArrowLeft'?-1:1))}
  if(e.ctrlKey&&e.key==='z'){e.preventDefault();e.shiftKey?redo():undo()}
 }window.addEventListener('keydown',keys);return()=>window.removeEventListener('keydown',keys)})
 function go(i,id){select(ids.map((a,j)=>j===i?id:a));page(i);pane(true);cell(null);if(i!==tab)mark([])}
 function open(i){if(innerWidth<=1000)nav(false);go(i,lookup(d,i,ids[i])?.id??d[i][0]?.id); if(v===2&&i===1)view(0)}
 function patch(obj,x=r){change(n=>Object.assign(lookup(n,tab,x.id),obj))}
 function edit(obj,x=r){patch({p:{...eff(d,x),...obj}},x)}
 function setField(k,val,x){if(k==='type')edit({t:+val},x);else if(k==='trigger'||k==='goal')edit({[k==='trigger'?'s':eff(d,x).t===1?'Q':'S']:val},x);else patch({[k]:val},x)}
 function input(x,[k,l,t],inline=false){
  const ref=typeof t==='number',opts=ref?[['','请选择'],...d[t].map(a=>[a.id,a.name+' · '+a.code])]:Array.isArray(t)?t.map(a=>[a,a]):k==='type'?types.map((a,i)=>[i,a]):null
  return <Field key={k} label={inline?'':l} v={k==='type'?eff(d,x).t:ref?x[k]:value(d,x,k)} options={opts} type={t==='n'||['trigger','goal'].includes(k)?'number':t==='date'?'date':'text'} set={val=>setField(k,ref&&val!==''?+val:val,x)} autoFocus={inline} onBlur={()=>inline&&cell(null)} onKeyDown={e=>{if(e.key==='Enter'||e.key==='Escape')e.target.blur()}}/>
 }
 function add(site='',sku=''){
  const id=Math.max(-1,...rows.map(x=>x.id))+1
  const next=[{name:'新站点',code:'ST-'+(100+id),kind:'配送中心',lon:'',lat:''},{name:'新产品',code:'P-'+(100+id),weight:1,box:1},{site,to:'',mode:'整车',time:1},{site,sku,pos:0,p:null},{site,sku,qty:10,code:'SO-'+(1001+id),date:'2027-02-01'}][tab]
  change(n=>n[tab].unshift({id,...next}));search({...query,[tab]:''});limit('');go(tab,id);if(v!==0)view(0)
 }
 const q=query[tab]||'',srt=sort[tab]||[]
 const list=rows.filter(x=>(!q||columns[tab].some(([k])=>String(value(d,x,k)).toLowerCase().includes(q.toLowerCase())))&&(!inv||!filter||source(d,x)===filter)).sort((x,y)=>srt[0]?String(value(d,x,srt[0])).localeCompare(String(value(d,y,srt[0])),'zh',{numeric:true})*srt[1]:0)
 function table(arr=list,cols=columns[tab]){
 return <div className="scroll" key={tab}><table><thead><tr><th>{inv?<input type="checkbox" aria-label="选择可见记录" checked={!!arr.length&&arr.every(a=>pick.includes(a.id))} onChange={e=>mark(e.target.checked?arr.map(a=>a.id):[])}/>: '#'}</th>{cols.map(([k,l])=><th key={k} onClick={()=>order({...sort,[tab]:[k,srt[0]===k?-srt[1]:1]})}>{l}{srt[0]===k?(srt[1]===1?' ↑':' ↓'):null}</th>)}</tr></thead>
 <tbody>{arr.map((x,i)=><tr key={x.id} className={x===r?'selected':''} onClick={()=>{if(x!==r)go(tab,x.id);else pane(true)}}>
 <td>{inv?<input type="checkbox" aria-label={'选择第'+(i+1)+'行'} checked={pick.includes(x.id)} onClick={e=>e.stopPropagation()} onChange={e=>mark(e.target.checked?[...pick,x.id]:pick.filter(id=>id!==x.id))}/>:i+1}</td>
 {cols.map((col,j)=>{const [k]=col,err=issue(d,tab,x),locked=k==='source'||(['trigger','goal'].includes(k)&&eff(d,x).t===2)
 return <td key={k} title={err||String(value(d,x,k))} className={['pos','trigger','goal','time','qty','weight','box'].includes(k)?'num':''} onDoubleClick={()=>!locked&&cell(x.id+k)} onPaste={e=>paste(e,x,k)} tabIndex={0} onKeyDown={e=>{if(e.key==='Enter'&&!locked&&!editing)cell(x.id+k)}}>
 {editing===x.id+k?input(x,col,true):<>{j===0&&err&&<AlertCircle className="error"/>}{k==='type'?<b className={'tag t'+eff(d,x).t}>{types[eff(d,x).t]}</b>:k==='source'?<span className="source"><i className={x.p?'blue':''}/>{source(d,x)}</span>:value(d,x,k)}</>}</td>})}</tr>)}</tbody></table>{!arr.length&&<p className="empty">暂无匹配记录</p>}</div>
 }
 function paste(e,x,k){
  if(editing)return
  e.preventDefault()
  const fields=columns[tab],row=list.indexOf(x),col=fields.findIndex(c=>c[0]===k),changes=[]
  for(const [i,line] of e.clipboardData.getData('text').trimEnd().split(/\r?\n/).entries())for(const [j,a] of line.split('\t').entries()){
   const target=list[row+i],field=fields[col+j]
   if(!target||!field||!['n','date',undefined].includes(field[2])||['type','source','trigger','goal'].includes(field[0]))return toast('请粘贴到已有行的普通数值或文本列')
   if(field[2]==='n'&&!Number.isFinite(+a))return toast('粘贴内容包含非数字')
   changes.push([target.id,field[0],field[2]==='n'?+a:a])
  }
  change(n=>changes.forEach(([id,k,a])=>lookup(n,tab,id)[k]=a));toast('已粘贴 '+changes.length+' 个单元格')
 }
 function matrix(){
  const targets=d[inv?1:0]
  return <div className="scroll"><table className="matrix"><thead><tr><th>{inv?'站点 / 产品':'起点 / 终点'}</th>{targets.map(x=><th key={x.id}>{x.name}</th>)}</tr></thead>
  <tbody>{d[0].map(a=><tr key={a.id}><th>{a.name}</th>{targets.map(b=>{
   const matches=list.filter(x=>x.site===a.id&&x[inv?'sku':'to']===b.id),x=matches[0]
   return <td key={b.id} className={matches.includes(r)?'chosen':''}>{matches.length?matches.map(x=><button key={x.id} onClick={()=>go(tab,x.id)}>{inv?metric==='type'?<b className={'tag t'+eff(d,x).t}>{types[eff(d,x).t]}</b>:value(d,x,metric):x.time+' h · '+x.mode}</button>):(!inv&&a.id===b.id||q||(inv&&filter)?'·':<Btn label="新增关系" icon={Plus} onClick={()=>inv?add(a.id,b.id):addLane(a.id,b.id)}/>)}</td>})}</tr>)}</tbody></table></div>
 }
 function addLane(a,b){const id=Math.max(-1,...rows.map(x=>x.id))+1;change(n=>n[2].push({id,site:a,to:b,mode:'整车',time:1}));go(2,id)}
 function library(scope){
  const site=r?.site??0
  const temp=scope==='站点默认'?d.defaults[site]??d.base:scope==='全局默认'?d.base:p??d.base
  show({scope,site,policy:clone(temp),targets:scope==='批量应用'?pick:[r?.id],name:''})
 }
 function apply(n,m){
  if(m.scope==='全局默认')n.base=m.policy
  else if(m.scope==='站点默认')n.defaults[m.site]=m.policy
  else if(m.scope==='新增模板')n.templates.push({name:m.name.trim(),p:m.policy})
  else for(const x of n[3])if(m.targets.includes(x.id)&&(!x.p||m.targets.length===1))x.p=m.scope==='恢复继承'?null:clone(m.policy)
 }
 function dialog(){
  if(!modal)return null
  const m=modal,scope=m.scope,close=()=>show(null),next=clone(d)
  if(scope)apply(next,m)
  const changed=next[3].filter(x=>key(eff(next,x))!==key(eff(d,lookup(d,3,x.id)))||source(next,x)!==source(d,lookup(d,3,x.id)))
  const restore=scope==='恢复继承',isNew=scope==='新增模板'
  const blocked=scope&&((!restore&&policyError(m.policy))||(isNew&&(!m.name.trim()||d.templates.some(t=>t.name===m.name.trim()))))
  return <div className="veil" onMouseDown={e=>e.target===e.currentTarget&&close()}><section role="dialog" className="dialog"><h2>{scope||m.title}<Btn icon={X} label="关闭" onClick={close}/></h2>
  {scope?<>{!restore&&<>{isNew?<Field label="模板名称" v={m.name} set={name=>show({...m,name})}/>:<Field label="从策略库载入参数" v={m.template??''} options={[[ '', '当前配置'],...d.templates.map((a,i)=>[i,a.name+' · '+types[a.p.t]])]} set={t=>show({...m,template:t,policy:t===''?(scope==='全局默认'?d.base:scope==='站点默认'?d.defaults[m.site]??d.base:p??d.base):clone(d.templates[t].p)})}/>}
  <PolicyFields p={m.policy} edit={o=>show({...m,policy:{...m.policy,...o}})}/>{policyError(m.policy)&&<p className="error">{policyError(m.policy)}</p>}</>}
  {!isNew&&<><h3>变更预览 · {changed.length} 条</h3>{(m.targets.length>1||scope.endsWith('默认'))&&<small>保留已有独立配置</small>}
  <div className="preview">{changed.map(x=>{const old=lookup(d,3,x.id);return <div key={x.id}>{value(d,x,'site')} · {value(d,x,'sku')}<span>{types[eff(d,old).t]} {calc(eff(d,old),x.pos).qty} → {types[eff(next,x).t]} {calc(eff(next,x),x.pos).qty} 件</span></div>})}</div></>}
  <button className="primary" disabled={!!blocked} onClick={()=>{change(n=>apply(n,m));close();mark([]);toast('已更新原型草稿')}}>应用到草稿</button></>:m.del?<><p>删除当前记录？如仍有关联引用，校验将阻止保存。</p><button className="primary" onClick={()=>{change(n=>n[tab]=n[tab].filter(x=>x.id!==r.id));close();mark([])}}>确认删除</button></>:<><h3>{errors.length?'有 '+errors.length+' 处需要修正':'未发现示例校验错误'}</h3>{errors.map(([i,x,err])=><button className="problem" key={i+'-'+x.id} onClick={()=>{limit('');search({});go(i,x.id);view(0);close()}}>{pages[i]} · 第 {d[i].indexOf(x)+1} 行　{err}<ChevronRight/></button>)}<p>本页草稿仅保留在当前窗口，刷新后恢复示例数据。</p><button className="primary" disabled={!!errors.length} onClick={()=>{save(d);close();toast('已保存到本页会话')}}>保存至本页</button></>}
  </section></div>
 }
 function diagram(){
  const pts=d[0].filter(x=>x.lon!==''&&x.lat!=='')
  const scale=(k,x)=>{const vs=pts.map(a=>a[k]);return (x[k]-Math.min(...vs))/(Math.max(...vs)-Math.min(...vs)||1)}
  const xy=x=>[90+scale('lon',x)*620,50+(1-scale('lat',x))*265]
  const related=list.filter(x=>tab===0?x.id===node:tab===1?d[3].some(a=>a.site===node&&a.sku===x.id):x.site===node||x.to===node)
  return <div className="network"><div className="map"><small><MapPin/>经纬度示意 · 非实际路径</small><svg viewBox="0 0 800 365">
  <defs><pattern id="dots" width="18" height="18" patternUnits="userSpaceOnUse"><circle cx="3" cy="3" r="1" fill="#cad7e8"/></pattern><marker id="arrow" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><path d="M0 0L6 3L0 6Z" fill="#6087c8"/></marker></defs><rect width="800" height="365" fill="url(#dots)"/>
  {d[2].map(l=>{const a=pts.find(x=>x.id===l.site),b=pts.find(x=>x.id===l.to);if(!a||!b)return null
  const [x,y]=xy(a),[u,w]=xy(b),len=Math.hypot(u-x,w-y)||1
  return <line key={l.id} x1={x} y1={y} x2={u-20*(u-x)/len} y2={w-20*(w-y)/len} stroke={l.site===node||l.to===node?'#3674e7':'#acbfd9'} strokeWidth="2.2" markerEnd="url(#arrow)" onClick={()=>go(2,l.id)}/>})}
  {pts.map(a=>{const [x,y]=xy(a),I=a.kind==='工厂'?Building2:a.kind==='客户'?MapPin:Warehouse
  return <g key={a.id} transform={'translate('+x+' '+y+')'} onClick={()=>{focus(a.id);const x=rows.find(x=>tab===0?x.id===a.id:x.site===a.id||x.to===a.id);if(x)go(tab,x.id);else pane(false)}}><circle r="18" fill={node===a.id?'#2563eb':'#fff'} stroke="#4681de" strokeWidth="2"/><I x="-10" y="-10" size={20} color={node===a.id?'white':'#3164b0'}/><text textAnchor="middle" y={a.kind==='工厂'?-26:38}>{a.name}</text></g>})}</svg></div>
  <h3>{lookup(d,0,node)?.name} · {pages[tab]} <small>{related.length} 条</small></h3>{table(related)}</div>
 }
 function panel(){
  if(!r||!right)return null
  return <aside className={'editor '+(v===1?'bottom':'')}><div className="edhead"><h3><SlidersHorizontal/>{inv?'策略设置':pages[tab]+'详情'}</h3>{inv&&<small style={{color:issue(d,tab,r)?"#c03035":"#087c67",fontWeight:600}}>{issue(d,tab,r)?"待修正":"试算补货 "+calc(p,r.pos).qty+" 件"}</small>}<Btn icon={Trash2} label="删除记录" onClick={()=>show({title:'删除记录',del:true})}/><Btn icon={X} label="收起详情" onClick={()=>pane(false)}/></div>
  <div className="edbody"><section>
  {inv?<><div className="identity"><strong>{value(d,r,'site')}<ChevronRight/>{value(d,r,'sku')}</strong><span className="source"><i className={r.p?'blue':''}/>{source(d,r)}</span></div>
  <div className="subactions"><Btn icon={BookOpen} label="策略库" onClick={()=>library('套用模板')}>策略库</Btn><button disabled={!lookup(d,0,r.site)} onClick={()=>library('站点默认')}>站点默认</button><button onClick={()=>library('全局默认')}>全局默认</button></div>
  {(r.site===''||r.sku==='')&&<div className="pair">{columns[3].slice(0,2).map(c=>input(r,c))}</div>}
  <PolicyFields p={p} edit={o=>edit(o)}/>
  <div className="subactions"><Btn icon={Plus} label="新增模板" onClick={()=>library('新增模板')}>另存为模板</Btn>{r.p&&<button onClick={()=>library('恢复继承')}>恢复继承</button>}</div>
  </>:<>{columns[tab].map(c=>input(r,c))}
  {tab===0&&<><h3>关联数据</h3>{[2,3,4].map(i=>{const a=d[i].filter(x=>x.site===r.id||x.to===r.id);return <button className="problem" key={i} disabled={!a.length} onClick={()=>{go(i,a[0].id);focus(r.id);view(2)}}>{pages[i]} · {a.length}<ChevronRight/></button>})}</>}
  {tab===1&&<div className="result">整箱重量 <b>{round(r.weight*r.box)} kg</b></div>}
  {tab===2&&<p>运输关系示意 · 未接入路由服务</p>}
  {tab===4&&<div className="result">需求重量 <b>{round(r.qty*(lookup(d,1,r.sku)?.weight||0))} kg</b></div>}
  </>}
  {issue(d,tab,r)&&<p className="error">{issue(d,tab,r)}</p>}</section>
  {inv&&<Trial p={p} pos={r.pos} set={pos=>patch({pos})}/>}</div></aside>
 }
 const matrixOn=v===1&&(inv||tab===2)
 return <><header><Btn icon={PanelLeft} label="切换导航" onClick={()=>nav(!left)}/><div className="brand"><Layers/>Anylo</div><span className="divider"/><span className="crumb"><FolderOpen/>华东供应链 <ChevronRight/> <GitBranch/>基准情景</span><span className="proto">交互原型</span><div className="space"/><Btn icon={Undo2} label="撤销" disabled={!past.length} onClick={undo}/><Btn icon={Redo2} label="重做" disabled={!future.length} onClick={redo}/><span className="divider"/><Btn icon={ShieldCheck} label="校验" onClick={()=>show({title:'数据校验'})}><span>校验</span></Btn><Btn className="primary" icon={Save} label="保存草稿" onClick={()=>show({title:'保存草稿'})}><span>保存草稿</span></Btn></header>
 <main>{left&&<nav><h2><Table2/>数据工坊</h2>{[0,1,2,3,4].map(i=>{const I=icons[i];return <React.Fragment key={i}>{i!==1&&<h4>{['基础数据','','网络关系','业务策略','需求管理'][i]}</h4>}<button className={i===tab?'active':''} onClick={()=>open(i)}><I/>{pages[i]}<small>{d[i].length}</small></button></React.Fragment>})}<div className="space"/><button onClick={()=>{data(initial);save(initial);back([]);forward([]);mark([]);select([0,0,0,0,0]);focus(0);search({});limit('');toast('已恢复示例')}}><RotateCcw/>重置示例</button></nav>}
 <div className="workspace"><div className="tabs">{[3,0,1,2,4].map(i=>{const I=icons[i];return <button key={i} className={i===tab?'current':''} onClick={()=>open(i)}><I/>{pages[i]}</button>})}</div>
 <div className="heading"><h1>{pages[tab]}</h1><span>{list.length} 条</span><div className="space"/><div className="seg">{[Table2,Grid3X3,Network].map((I,i)=><Btn key={i} icon={I} label={layouts[i]} className={v===i?'on':''} onClick={()=>{if(i===2)focus(tab===0?r?.id:r?.site??0);view(i)}}><span>{['明细',inv||tab===2?'矩阵':'上下','网络'][i]}</span></Btn>)}</div><Btn icon={PanelRight} label="切换详情" onClick={()=>pane(!right)}/></div>
 <div className="tools"><div className="search"><Search/><input placeholder={'搜索'+pages[tab]} value={q} onChange={e=>search({...query,[tab]:e.target.value})}/>{q&&<Btn icon={X} label="清空搜索" onClick={()=>search({...query,[tab]:''})}/>}</div>
 {inv&&<div className="filter"><Filter/><select aria-label="筛选策略来源" value={filter} onChange={e=>limit(e.target.value)}><option value="">全部来源</option>{['独立配置','站点默认','全局默认'].map(a=><option key={a}>{a}</option>)}</select></div>}
 {inv&&matrixOn&&<select aria-label="矩阵指标" value={metric} onChange={e=>indicator(e.target.value)}>{columns[3].slice(2).map(([k,l])=><option value={k} key={k}>{l}</option>)}</select>}
 <div className="space"/>{inv&&pick.length>0&&<button className="outline" onClick={()=>library('批量应用')}>批量应用 ({pick.length})</button>}<Btn icon={Plus} label="新增记录" className="outline" onClick={()=>add()}>新增</Btn></div>
 <div className={'body '+(v===1?'vertical':'')}><div className="data">{v===2?diagram():matrixOn?matrix():table()}</div>{panel()}</div>
 </div></main>
 <footer><span><FilePenLine/>{dirty?'草稿已修改 · '+count+' 条':'示例数据 · '+rows.length+' 条'}</span><div className="switch"><Btn icon={ChevronLeft} label="上一布局" onClick={()=>view(v-1)}/><b>{variants[v]}　{layouts[v]}</b><Btn icon={ChevronRight} label="下一布局" onClick={()=>view(v+1)}/></div><button className={errors.length?'error':'ok'} onClick={()=>show({title:'数据校验'})}>{errors.length?<AlertCircle/>:<CheckCircle2/>}{errors.length?errors.length+' 处错误':'示例校验通过'}</button></footer>
 {msg&&<div className="toast">{msg}</div>}{dialog()}</>
}
createRoot(document.getElementById('root')).render(<App/>)
