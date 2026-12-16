import {check} from './imports.mjs'
import {setupStoreReader,validId,quantity} from './store-reader.mjs'

const text=value=>typeof value==='string'?value:''
function base(row){
  check(validId(row?.id),'平台草稿编号无效，请重新获取。')
  return {id:row.id,name:text(row.name),category:text(row.category),path:text(row.path),cid:text(row.cid)}
}

function summarize(rows){
  const seen=new Set()
  return rows.map(row=>{
    const draft=base(row)
    check(!seen.has(draft.id))
    seen.add(draft.id)
    return {...draft,updatedAt:quantity(row.updatedAt),sourceType:quantity(row.sourceType)}
  })
}

// 仅在查看详情时返回商品图片，剔除带查询参数或非平台图床的地址。
function images(urls){
  return Array.isArray(urls)?urls.filter(url=>typeof url==='string'&&/^https:\/\/img\.kwcdn\.com\/[^?#\s\\]+$/.test(url)):[]
}
function detail(row,draftId){
  check(row?.id===draftId&&Array.isArray(row.attributes)&&Array.isArray(row.skus),'草稿资料不完整，请重新获取。')
  return {...base(row),
    attributes:row.attributes.map(a=>({name:text(a.name),value:text(a.value)})),
    skus:row.skus.map(s=>({code:text(s.code),spec:text(s.spec),price:quantity(s.price),currency:text(s.currency)})),
    images:images(row.images),detailImages:images(row.detailImages),packageImages:images(row.packageImages)}
}

export function setupStoreDrafts(db,storeHealth,call){
  return setupStoreReader(db,storeHealth,{table:'store_drafts',summarize,detail,call})
}
