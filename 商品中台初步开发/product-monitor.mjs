import {check} from './imports.mjs'
import {setupStoreReader,validId,quantity} from './store-reader.mjs'

const field=value=>typeof value==='string'?value:''

// 平台按款返回。累计销量属于商品，今日销量和实库存属于 SKU。
// 只保留展示字段，不能把整份响应或登录信息写入快照。
function summarize(rows,previous){
  const grouped=new Map(),seenStyles=new Set(),seenSkus=new Set()
  const old=new Map(previous.map(p=>[p.id,p]))
  for(const r of rows){
    check(validId(r.id)&&validId(r.skc)&&!seenStyles.has(r.skc)&&Array.isArray(r.skus))
    seenStyles.add(r.skc)
    const skus=r.skus.map(s=>{
      check(validId(s.id)&&!seenSkus.has(s.id))
      seenSkus.add(s.id)
      return {id:s.id,code:field(s.code),spec:field(s.spec),today:quantity(s.today),
        stock:quantity(s.stock),price:quantity(s.price),currency:field(s.currency)}
    })
    if(!grouped.has(r.id))grouped.set(r.id,{id:r.id,name:field(r.name),category:field(r.category),
      createdAt:quantity(r.createdAt),styles:[],total:quantity(r.total)})
    const p=grouped.get(r.id)
    if(p.total!==quantity(r.total))p.total=null
    p.styles.push({skc:r.skc,code:field(r.code),status:quantity(r.status),secondary:quantity(r.secondary),
      week:quantity(r.week),skus})
  }
  for(const p of grouped.values()){
    // 多款时近 7 天字段的去重口径不确定，仅在款式明细中列出。
    p.week=p.styles.length===1?p.styles[0].week:null
    const skus=p.styles.flatMap(s=>s.skus)
    for(const k of ['today','stock']){
      const known=skus.filter(s=>s[k]!==null)
      p[k]=known.length?known.reduce((sum,s)=>sum+s[k],0):null
      p[k+'Partial']=!!known.length&&(known.length<skus.length||p.styles.some(s=>!s.skus.length))
    }
    const prior=old.get(p.id)
    if(!prior)continue
    p.previousTotal=prior.total
    for(const s of p.styles){
      const before=prior.styles.find(a=>a.skc===s.skc)
      if(before&&before.status!==null&&s.status!==null&&
         (before.status!==s.status||(s.status===200&&before.secondary!==null&&s.secondary!==null&&before.secondary!==s.secondary))){
        s.previous={status:before.status,secondary:before.secondary}
      }
    }
  }
  return [...grouped.values()]
}

export function setupProductMonitor(db,storeHealth,call){
  return setupStoreReader(db,storeHealth,{table:'product_monitor',summarize,call,interval:30000})
}
