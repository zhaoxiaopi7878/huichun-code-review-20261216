import {execFile} from 'node:child_process'
import {interpreter,runtimeError} from './python-runtime.mjs'
import {fileURLToPath} from 'node:url'
import {promisify} from 'node:util'
import {check} from './imports.mjs'

const script=fileURLToPath(new URL('./store_health.py',import.meta.url))
const run=promisify(execFile)
const states=new Set(['valid','expired','denied','changed','limited','network','unbound','unavailable','local_error'])
const validId=id=>typeof id==='string'&&/^[1-9][0-9]{0,23}$/.test(id)

async function invoke(args){
  try{
    const {stdout}=await run(interpreter,['-B','-X','utf8',script,...args],
      {encoding:'utf8',windowsHide:true,timeout:args.length?20000:5000,maxBuffer:256*1024})
    return JSON.parse(stdout)
  }catch(err){
    if(args.length && err.killed)return {state:'network'}
    throw Error(runtimeError(err.code)||'无法启动授权检测，请检查主机上的 Python 环境和店铺工具。')
  }
}

export function setupStoreHealth(db,call=invoke){
  // 只存检测结论。授权版本改变后，旧结论不再显示。
  db.exec('CREATE TABLE IF NOT EXISTS store_health (store_id TEXT PRIMARY KEY, alias TEXT NOT NULL, version TEXT NOT NULL, state TEXT NOT NULL, checked_at INTEGER NOT NULL)')
  const read=db.prepare('SELECT state,checked_at AS checkedAt FROM store_health WHERE store_id=? AND alias=? AND version=?')
  const save=db.prepare('INSERT OR REPLACE INTO store_health(store_id,alias,version,state,checked_at) VALUES(?,?,?,?,?)')
  let busy=false, pauseUntil=0
  async function list(){
    const {stores}=await call([])
    check(Array.isArray(stores),'无法读取店铺清单，请检查主机上的授权数据库。')
    return stores.map(({id,name,alias,updated})=>{
      check(validId(id)&&typeof alias==='string'&&typeof name==='string'&&typeof updated==='string'&&
            Number.isFinite(Date.parse(updated)),'店铺信息异常，请检查主机上的授权数据库。')
      const result=read.get(id,alias,updated)
      return {id,name,alias,updated,...(result&&states.has(result.state)?result:{state:'unchecked',checkedAt:null})}
    })
  }
  return async payload=>{
    const keys=Object.keys(payload)
    if(!keys.length)return {stores:await list()}
    const {storeId,updated}=payload
    check(keys.length===2 && validId(storeId) && typeof updated==='string','检测参数无效，请刷新店铺清单。')
    check(!busy,'正在检测店铺，请等本次检测结束。')
    check(Date.now()>=pauseUntil,'平台暂时限制请求，请稍后再试。')
    busy=true
    try{
      const store=(await list()).find(s=>s.id===storeId)
      check(store&&store.updated===updated,'店铺授权已更新，请刷新清单后再检测。')
      check(!store.checkedAt||Date.now()-store.checkedAt>=10000,'刚刚已完成检测，请稍后再试。')
      const {state}=await call([store.id,store.updated])
      const stores=await list()
      const row=stores.find(s=>s.id===store.id&&s.alias===store.alias&&s.updated===store.updated)
      if(!row||state==='stale')return {stores,stale:true}
      check(states.has(state),'没有得到可识别的检测结果，请稍后重试。')
      if(state==='limited')pauseUntil=Date.now()+60000
      row.checkedAt=Date.now()
      row.state=state
      save.run(row.id,row.alias,row.updated,state,row.checkedAt)
      return {stores}
    }finally{busy=false}
  }
}
