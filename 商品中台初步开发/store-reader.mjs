import {execFile} from 'node:child_process'
import {fileURLToPath} from 'node:url'
import {promisify} from 'node:util'
import {createInterface} from 'node:readline'
import {check} from './imports.mjs'
import {interpreter,runtimeError} from './python-runtime.mjs'

const run=promisify(execFile)
const unavailable=new Set(['expired','denied','changed','local_error','unbound'])
const failures=new Set([...unavailable,'limited','network','unavailable','incomplete'])
export const validId=id=>typeof id==='string'&&/^[1-9]\d{0,23}$/.test(id)
export const quantity=value=>Number.isSafeInteger(value)&&value>=0?value:null

// 进度通道只传固定阶段和计数。忽略解释器警告，不转发子进程的原始输出。
const stages=new Set(['identity','page','verify','saving','restart'])
function progressEvent(line){
  if(line.length>1024)return
  let event
  try{event=JSON.parse(line)}catch{return}
  if(!stages.has(event?.stage))return
  const {stage,page,done,total,received,bytes}=event
  if([page,done,received].some(x=>quantity(x)===null)||
     (total!=null&&(quantity(total)===null||done>total))||
     (bytes!=null&&(quantity(bytes)===null||received>bytes)))return
  return {stage,page,done,total:total??null,received,bytes:bytes??null}
}

async function invoke(script,args,report,signal){
  let cancel
  try{
    const task=run(interpreter,['-B','-X','utf8',script,...args,...(signal?['--watch-input']:[])],
      {encoding:'utf8',windowsHide:true,timeout:300000,maxBuffer:64*1024*1024})
    if(signal){
      // Windows 虚拟环境可能经启动器创建解释器，关闭管道可直接通知本店采集进程。
      task.child.stdin.on('error',()=>{})
      cancel=()=>task.child.stdin.end()
      signal.addEventListener('abort',cancel,{once:true})
      if(signal.aborted)cancel()
    }
    if(report){
      createInterface({input:task.child.stderr,crlfDelay:Infinity}).on('line',line=>{
        const event=progressEvent(line)
        if(event)report(event)
      })
    }
    const {stdout}=await task
    return JSON.parse(stdout)
  }catch(err){
    if(runtimeError(err.code))throw Error(runtimeError(err.code))
    return {state:err.killed?'network':'unavailable'}
  }finally{if(cancel)signal.removeEventListener('abort',cancel)}
}

// 两个模块只共享读取、授权复核及缓存流程，表名和脚本均由服务端固定。
export function setupStoreReader(db,storeHealth,{table,summarize,call,interval=0,detail}){
  check(['product_monitor','store_drafts'].includes(table))
  const script=fileURLToPath(new URL('./'+table+'.py',import.meta.url))
  call??=(...args)=>invoke(script,...args)
  db.exec(`CREATE TABLE IF NOT EXISTS ${table} (
    store_id TEXT PRIMARY KEY, alias TEXT NOT NULL, version TEXT NOT NULL, state TEXT NOT NULL,
    attempted_at INTEGER NOT NULL, read_at INTEGER, previous_at INTEGER, products TEXT NOT NULL)`)
  const read=db.prepare(`SELECT state,attempted_at AS attemptedAt,read_at AS readAt,previous_at AS previousAt,products
                         FROM ${table} WHERE store_id=? AND alias=? AND version=?`)
  const save=db.prepare(`INSERT OR REPLACE INTO ${table} VALUES(?,?,?,?,?,?,?,?)`)
  const active=new Set()
  let pauseUntil=0
  function snapshot(s){
    const row=read.get(s.id,s.alias,s.updated)
    // 商品读取也可能比上次授权检测更早发现失效。重新检测通过后才恢复该店。
    const health=unavailable.has(row?.state)&&row.attemptedAt>(s.checkedAt||0)?row.state:s.state
    return {id:s.id,name:s.name,updated:s.updated,health,blocked:unavailable.has(health),
      state:row?.state??'unread',attemptedAt:row?.attemptedAt??null,readAt:row?.readAt??null,
      previousAt:row?.previousAt??null,products:row?JSON.parse(row.products):[]}
  }
  function validTarget(target){
    return target&&typeof target==='object'&&Object.keys(target).length===2&&
      validId(target.storeId)&&typeof target.updated==='string'
  }
  async function readOne(payload,report,signal,initial){
    const {draftId,...target}=payload
    const {storeId,updated}=target
    const single=Object.hasOwn(payload,'draftId')
    check(validTarget(target)&&(!single||(detail&&validId(draftId))),'读取参数无效，请刷新页面。')
    check(!active.has(storeId),'正在读取这家店铺，请等本次读取完成。')
    check(Date.now()>=pauseUntil,'平台暂时限制请求，请稍后再试。')
    active.add(storeId)
    try{
      const find=async()=> (await storeHealth({})).stores.find(s=>s.id===storeId&&s.updated===updated)
      const s=initial?initial.get(storeId):await find()
      const stale='店铺授权已变更，请刷新页面后再读取。'
      check(s&&s.updated===updated,stale)
      const store=snapshot(s)
      check(!store.blocked,'店铺授权不可用，请先在系统设置中重新检测。')
      if(single)check(store.products.some(p=>p.id===draftId),'草稿清单已变更，请重新获取。')
      else if(interval)check(!store.attemptedAt||Date.now()-store.attemptedAt>=interval,'刚刚已读取此店铺，请稍后再试。')
      check(Date.now()>=pauseUntil,'平台暂时限制请求，请稍后再试。')
      signal?.throwIfAborted()
      const result=await call(single?[storeId,updated,draftId]:[storeId,updated],report,signal)
      if(result.state==='limited')pauseUntil=Date.now()+60000
      signal?.throwIfAborted()
      const current=await find()
      signal?.throwIfAborted()
      check(current&&current.alias===s.alias&&!unavailable.has(current.state)&&result.state!=='stale',stale)
      if(single){
        if(result.state!=='ok')return {state:failures.has(result.state)?result.state:'unavailable'}
        return {state:'ok',detail:detail(result.detail,draftId)}
      }
      store.health=current.state
      store.state=failures.has(result.state)?result.state:'incomplete'
      store.attemptedAt=Date.now()
      if(result.state==='ok'&&Array.isArray(result.rows)){
        try{
          store.products=summarize(result.rows,store.products)
          store.previousAt=store.readAt
          store.readAt=store.attemptedAt
          store.state='ok'
        }catch{store.state='incomplete'}
      }
      // 失败只更新本次尝试的结论，整店完整读取后才替换上次数据。
      save.run(s.id,s.alias,s.updated,store.state,store.attemptedAt,store.readAt,store.previousAt,JSON.stringify(store.products))
      return {store:unavailable.has(store.state)?snapshot(current):store}
    }finally{active.delete(storeId)}
  }
  return async (payload,report,signal)=>{
    check(payload&&typeof payload==='object'&&!Array.isArray(payload))
    const keys=Object.keys(payload)
    if(!keys.length)return {stores:(await storeHealth({})).stores.map(snapshot)}
    if(!Object.hasOwn(payload,'targets'))return readOne(payload,report,signal)
    const {targets}=payload
    check(keys.length===1&&Array.isArray(targets)&&targets.length&&targets.every(validTarget)&&
      new Set(targets.map(s=>s.storeId)).size===targets.length&&typeof report==='function',
      '批量读取清单无效，请刷新页面。')
    // 只读取一次初始授权清单。所有目标独立开始，完成时仍须逐店复核绑定版本。
    const initial=new Map((await storeHealth({})).stores.map(s=>[s.id,s]))
    signal?.throwIfAborted()
    const group=new AbortController()
    const stop=()=>group.abort()
    let limited=false
    signal?.addEventListener('abort',stop,{once:true})
    try{
      await Promise.all(targets.map(async target=>{
        const storeId=target.storeId
        const progress=value=>{
          if(!group.signal.aborted)report({storeId,progress:value})
        }
        try{
          const {store}=await readOne(target,progress,group.signal,initial)
          report({store})
          if(store.state==='limited'){
            limited=true
            stop()
          }
        }catch(e){
          if(!group.signal.aborted)report({storeId,error:/^[\u4e00-\u9fff]/.test(e.message)?e.message:'此店铺读取失败，请稍后重试。'})
        }
      }))
      return {complete:true,limited}
    }finally{signal?.removeEventListener('abort',stop)}
  }
}
