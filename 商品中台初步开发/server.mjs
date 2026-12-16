import {setupCatalog} from './catalog.mjs'
import {agreement,logisticsError,normalizeLogistics} from './property-rules.mjs'
import {checkRuntime} from './python-runtime.mjs'
import {imageGroups,suggestOriginal} from './groups.mjs'
import {setupStoreHealth} from './store-health.mjs'
import {setupProductMonitor} from './product-monitor.mjs'
import {setupStoreDrafts} from './store-drafts.mjs'
import {createServer} from 'node:http'
import {DatabaseSync} from 'node:sqlite'
import {createHash,randomBytes,scryptSync,timingSafeEqual} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {lstat,open} from 'node:fs/promises'
import {init,transaction,template,preview,handleJob,check,library,configureLibrary,python} from './imports.mjs'

const port=Number(process.env.PORT||8710), host='127.0.0.1:'+port
const monitorOnly=process.argv.includes('--monitor-only')
const monitorRoutes=new Set(['/state','/login','/logout','/product-monitor'])
// 浏览器按主机共享 Cookie，备用端口使用独立会话名，避免挤掉正常入口的登录。
const sessionName=port===8710?'hub':'hub_'+port
const sessionPattern=new RegExp('(?:^|; *)'+sessionName+'=([a-f0-9]{48})(?:;|$)')
const db=new DatabaseSync(new URL(process.env.TEST_DB||'local.sqlite',import.meta.url))
db.exec('CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY,salt TEXT,hash BLOB,role TEXT); CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY AUTOINCREMENT,data TEXT,rev INTEGER)')
init(db)
const editor=setupCatalog(db)
const storeHealth=setupStoreHealth(db)
const productMonitor=setupProductMonitor(db,storeHealth)
const storeDrafts=monitorOnly?null:setupStoreDrafts(db,storeHealth)
const sessions=new Map(), token=()=>randomBytes(24).toString('hex')
const ready=()=>!!db.prepare('SELECT 1 FROM users LIMIT 1').get()
const shops=['示例店铺E','示例店铺A','示例店铺B','示例店铺C','示例店铺D','示例店铺F']
const assets={'/index.html':'text/html;charset=utf-8','/app.js':'text/javascript;charset=utf-8','/style.css':'text/css;charset=utf-8'}
for(const module of ['editor.mjs','property-rules.mjs','store-health-view.mjs','groups-view.mjs','product-monitor-view.mjs','store-drafts-view.mjs','draft-ledger-view.mjs'])assets['/'+module]='text/javascript;charset=utf-8'
assets['/product-monitor.css']='text/css;charset=utf-8'
assets['/draft-ledger.css']='text/css;charset=utf-8'
assets['/editor.css']='text/css;charset=utf-8'
for(const name of ['icons','logo','folder','excel','studio'])assets['/assets/'+name+'.svg']='image/svg+xml'
const excel='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
const state=()=>db.prepare('SELECT * FROM products ORDER BY id DESC').all().map(r=>{
  const {fields,...item}=JSON.parse(r.data)
  return {...item,id:r.id,rev:r.rev}
})
function get(id,rev){
  const row=db.prepare('SELECT * FROM products WHERE id=?').get(id)
  check(row&&row.rev===rev,'商品已变动，请刷新列表')
  return {...row,p:JSON.parse(row.data)}
}
function update(row){
  Object.assign(row.p.fields??={},agreement)
  db.prepare('UPDATE products SET data=?,rev=rev+1 WHERE id=?').run(JSON.stringify({...row.p,date:Date.now()}),row.id)
}
function edit({id,rev,changes}){
  const row=get(id,rev), p=row.p
  check(changes&&typeof changes==='object')
  const f=p.fields || {'商品标题':p.title,'SKU编码':p.sku,'SKU价格(元)':p.price,'商品描述':p.desc}
  for(const [name,v] of Object.entries(changes)){
    check(Object.hasOwn(f,name)&&!['商品标识','商品图片标识','店铺ID'].includes(name)&&typeof v==='string'&&v.length<=32767)
    if(name==='SKU价格(元)'&&v!==f[name])check(!v||/^\d{1,10}(\.\d{1,2})?$/.test(v),'价格请填写非负数字，最多两位小数')
    f[name]=v
  }
  check(f['商品标题']?.trim(),'请输入商品标题')
  editor.validateSpecs(f,p.draft?.cid)
  const issue=logisticsError(f)
  check(!issue,issue?.[1])
  normalizeLogistics(f)
  p.fields=f
  Object.assign(p,{title:f['商品标题'],price:f['SKU价格(元)']||'',sku:f['SKU编码']||'',desc:f['商品描述']||''})
  update(row)
}
async function read(req,limit){
  const chunks=[]
  let size=0
  for await(const chunk of req){
    size+=chunk.length
    check(size<=limit*1048576,'文件过大，本次请求上限为 '+limit+' MB')
    chunks.push(chunk)
  }
  return Buffer.concat(chunks)
}
function ledgerId(id){
  check(typeof id==='string'&&/^[1-9]\d{0,19}$/.test(id)&&BigInt(id)<=18446744073709551615n)
  return id
}
function ledgerQuery(payload){
  check(payload&&typeof payload==='object'&&!Array.isArray(payload))
  const keys=Object.keys(payload)
  if(Object.hasOwn(payload,'id')){
    check(keys.length===1)
    return {id:ledgerId(payload.id)}
  }
  if(Object.hasOwn(payload,'view')){
    check(keys.length===1&&payload.view==='stores')
    return {view:'stores'}
  }
  check(keys.every(key=>['storeId','term','source','page','status'].includes(key)))
  const {storeId,term='',source='',page=1,status=''}=payload
  check(typeof storeId==='string'&&/^[1-9]\d{0,63}$/.test(storeId),'请选择有效店铺')
  check(['','pending','verified','missing'].includes(status))
  check(typeof term==='string'&&term.length<=300&&!/[\u0000-\u001f]/.test(term))
  check(['','hub','history'].includes(source)&&Number.isInteger(page)&&page>=1&&page<=1000000)
  return {storeId,term:term.trim(),source,page,...(status?{status}:{})}
}
function imageMime(bytes){
  if(bytes.subarray(0,8).equals(Buffer.from('89504e470d0a1a0a','hex')))return 'image/png'
  if(bytes.subarray(0,3).equals(Buffer.from('ffd8ff','hex')))return 'image/jpeg'
  if(bytes.toString('latin1',0,4)==='RIFF'&&bytes.toString('latin1',8,12)==='WEBP')return 'image/webp'
}
async function ledgerImage(params){
  const id=ledgerId(params.get('id')),index=params.get('index')
  check(params.size===2&&index!==null&&/^(0|[1-9]\d{0,2})$/.test(index)&&Number(index)<=200)
  // 只接收明细编号和图片序号。按归档清单定位文件，不使用请求中的路径或文件名。
  const {sha256,mime,size}=await python({dir:'.',request:{id,image:Number(index)}},'ledger')
  const invalid='归档图片缺失或校验未通过'
  check(typeof sha256==='string'&&/^[0-9a-f]{64}$/.test(sha256)&&
    ['image/jpeg','image/png','image/webp'].includes(mime)&&Number.isInteger(size)&&size>0&&size<=32*1048576,invalid)
  const root=new URL('./draft-media/',import.meta.url)
  const shard=new URL(sha256.slice(0,2)+'/',root),path=new URL(sha256,shard)
  try{
    const [base,dir,entry]=await Promise.all([lstat(root),lstat(shard),lstat(path)])
    check(base.isDirectory()&&dir.isDirectory()&&entry.isFile()&&entry.size===size)
    const handle=await open(path,'r')
    try{
      const bytes=await handle.readFile()
      check(bytes.length===size&&imageMime(bytes)===mime&&createHash('sha256').update(bytes).digest('hex')===sha256)
      return {bytes,mime}
    }finally{await handle.close()}
  }catch{throw Error(invalid)}
}
const server=createServer(async(req,res)=>{
  res.setHeader('Cache-Control','no-store')
  res.setHeader('X-Frame-Options','DENY')
  res.setHeader('X-Content-Type-Options','nosniff')
  res.setHeader('Content-Security-Policy',"default-src 'self'; img-src 'self' data: blob: https://img.kwcdn.com; style-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'")
  function send(v){res.setHeader('Content-Type','application/json');res.end(JSON.stringify(v))}
  function file(bytes,mime,name){
    check(bytes,'文件不存在')
    if(name)res.setHeader('Content-Disposition',"attachment; filename*=UTF-8''"+encodeURIComponent(name))
    res.setHeader('Content-Type',mime)
    res.end(bytes)
  }
  try{
    check(req.headers.host===host)
    const url=new URL(req.url,'http://'+host)
    const path=url.pathname==='/'?'/index.html':url.pathname
    // 监控专用入口只复用已有账号，不允许建号或访问其他业务接口。
    if(monitorOnly&&!(req.method==='GET'?Object.hasOwn(assets,path):monitorRoutes.has(path))){
      res.writeHead(404);return res.end()
    }
    const sid=req.headers.cookie?.match(sessionPattern)?.[1]
    let user=sessions.get(sid)
    if(user?.expires<Date.now()){sessions.delete(sid);user=null}
    const admin=()=>{if(user?.role!=='admin'){res.statusCode=403;throw Error('请重新登录管理员账号')}}
    if(req.method==='GET'){
      if(Object.hasOwn(assets,path))return file(readFileSync(new URL('.'+path,import.meta.url)),assets[path])
      admin()
      if(path==='/draft-ledger-image'){
        const image=await ledgerImage(url.searchParams)
        return file(image.bytes,image.mime)
      }
      const id=Number(url.searchParams.get('id'))
      if(path==='/template')return file(readFileSync(template),excel,'上架入参表.xlsx')
      if(path==='/original'){
        const record=db.prepare('SELECT original,filename FROM imports WHERE id=?').get(id)
        return file(record?.original,excel,record?.filename)
      }
      if(path==='/thumb')return file(db.prepare('SELECT thumb FROM source WHERE owner=?').get(id)?.thumb,'image/jpeg')
      if(path==='/image'){
        const image=db.prepare('SELECT bytes,mime FROM media WHERE id=?').get(id)
        return file(image?.bytes,image?.mime)
      }
      res.writeHead(404);return res.end()
    }
    check(req.method==='POST'&&req.headers.origin==='http://'+host)
    if(path==='/preview'){
      admin()
      return send(await preview(db,user,url.searchParams.get('name')||'',await read(req,15)))
    }
    if(['/finish','/discard'].includes(path)){
      admin()
      return send(await handleJob(db,user,url))
    }
    check(req.headers['content-type']==='application/json')
    const payload=JSON.parse(await read(req,2))
    const {name,password,id,rev,stores,items}=payload
    if(['/setup','/login','/user'].includes(path)){
      if(path==='/user')admin()
      if(path==='/setup')check(!ready(),'管理员已创建，请刷新登录')
      check(typeof name==='string'&&name.trim()&&name.length<=40&&typeof password==='string'&&password.length>=8&&password.length<=128,'请输入账号和 8 至 128 位密码')
      let row=db.prepare('SELECT * FROM users WHERE name=?').get(name)
      if(path!=='/login'){
        check(!row,'账号已存在')
        const salt=token(),role=path==='/setup'?'admin':'user'
        db.prepare('INSERT INTO users VALUES(?,?,?,?)').run(name,salt,scryptSync(password,salt,64),role)
        if(role==='user')return send({})
        row={role}
      }else check(row&&timingSafeEqual(row.hash,scryptSync(password,row.salt,64)),'账号或密码错误')
      const key=token()
      sessions.delete(sid)
      sessions.set(key,{name,role:row.role,expires:Date.now()+28800000})
      res.setHeader('Set-Cookie',sessionName+'='+key+'; HttpOnly; SameSite=Strict; Path=/')
      return send({})
    }
    if(path==='/logout'){sessions.delete(sid);res.setHeader('Set-Cookie',sessionName+'=; Max-Age=0; Path=/; HttpOnly');return send({})}
    if(path==='/state'){
      if(user?.role!=='admin')return send({ready:ready(),user})
      if(monitorOnly)return send({ready:true,user,productMonitor:true,monitorOnly:true})
      return send({ready:true,user,shops,storeHealth:true,productMonitor:true,storeDrafts:true,draftLedger:true,imageGroups:true,folder:library(),users:db.prepare('SELECT name,role FROM users').all(),items:state(),
        batches:db.prepare('SELECT id,filename,folder,date,amount FROM imports ORDER BY id DESC').all()})
    }
    admin()
    if(path==='/store-health')return send(await storeHealth(payload))
    if(path==='/product-monitor'||path==='/store-drafts'){
      const reader=path==='/store-drafts'?storeDrafts:productMonitor
      const multi=Array.isArray(payload?.targets)
      if(!multi&&!payload?.storeId)return send(await reader(payload))
      // 每批只占用一个浏览器连接，按店铺独立回传进度与完整结果。
      const controller=new AbortController()
      res.on('close',()=>{if(!res.writableEnded)controller.abort()})
      if(payload?.draftId||req.headers.accept!=='application/x-ndjson')return send(await reader(payload,undefined,controller.signal))
      res.setHeader('Content-Type','application/x-ndjson; charset=utf-8')
      const result=await reader(payload,event=>{
        if(!res.destroyed&&!res.writableEnded)res.write(JSON.stringify(multi?event:{progress:event})+'\n')
      },controller.signal)
      if(!res.destroyed)res.end(JSON.stringify(result)+'\n')
      return
    }
    if(path==='/catalog')return send(await editor.catalog(payload))
    if(path==='/draft-ledger')return send(await python({dir:'.',request:ledgerQuery(payload)},'ledger'))
    if(path==='/image-groups')return send(await imageGroups(db,user,editor,payload))
    if(path==='/listed'){
      if(id!==undefined){
        check(typeof id==='string'&&/^[1-9]\d{0,19}$/.test(id))
        return send(await python({dir:'.',request:{id}},'listed'))
      }
      const {term='',before=''}=payload
      check(typeof term==='string'&&term.length<=300&&typeof before==='string'&&/^\d{0,20}$/.test(before))
      return send(await python({dir:'.',request:{term:term.trim(),before}},'listed'))
    }
    if(path==='/draft')return send(editor.save(payload))
    if(path==='/library')return send(await configureLibrary(payload))
    if(path==='/detail'){
      const product=get(id,rev).p
      Object.assign(product.fields??={},agreement)
      const p=payload.suggest?await suggestOriginal(db,product,editor):product
      return send({p,media:db.prepare('SELECT id,path,sku FROM media WHERE owner=? ORDER BY id').all(id)})
    }
    if(path==='/delete'){get(id,rev);db.prepare('DELETE FROM products WHERE id=?').run(id)}
    else if(path==='/edit')edit(payload)
    else if(path==='/assign'){
      check(Array.isArray(stores)&&stores.every(s=>shops.includes(s))&&Array.isArray(items)&&items.length>0)
      transaction(db,()=>{
        for(const item of items){
          const row=get(item.id,item.rev)
          row.p.stores=[...new Set(items.length===1?stores:[...row.p.stores,...stores])]
          update(row)
        }
      })
    }else throw Error('未知操作')
    send({})
  }catch(err){
    if(res.destroyed)return
    const error=/^[\u4e00-\u9fff]/.test(err.message)?err.message:'请求失败，请检查文件格式和本机服务'
    if(res.headersSent)return res.end(JSON.stringify({error})+'\n')
    if(res.statusCode===200)res.statusCode=400
    send({error})
  }
})
server.requestTimeout=600000
server.listen(port,'127.0.0.1',()=>{
  console.log('汇纯商品中台 http://'+host)
  checkRuntime().catch(error=>console.warn(error.message))
})
