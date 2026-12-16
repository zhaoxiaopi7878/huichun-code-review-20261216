import test from 'node:test'
import assert from 'node:assert/strict'
import {DatabaseSync} from 'node:sqlite'
import {setupStoreDrafts} from './store-drafts.mjs'

const updated='2026-12-15T08:00:00Z'
const [a,b]=['90071992547409934','90071992547409935'].map(storeId=>({storeId,updated}))
const draftId='990000000000000123'
const product={id:draftId,name:'清洁剂',category:'家居',updatedAt:1797300000000,privateField:'hidden'}

function fixture(t,read){
  const db=new DatabaseSync(':memory:')
  t.after(()=>db.close())
  const shops=[a,b].map(({storeId:id})=>({id,name:'同名店',alias:'demo',state:'valid',updated}))
  const health=async()=>({stores:structuredClone(shops)})
  const calls=[]
  const open=()=>setupStoreDrafts(db,health,async args=>{
    calls.push(args)
    return read(...args)
  })
  return {db,shops,calls,reader:open(),open}
}

test('批量获取按店铺隔离相同草稿 ID，缓存只含清单字段',async t=>{
  const {db,reader,open,calls}=fixture(t,id=>({state:'ok',rows:[{...product,name:id}]}))
  assert.deepEqual((await reader({})).stores.map(s=>s.state),['unread','unread'])
  assert.equal(calls.length,0)
  const events=[]
  assert.deepEqual(await reader({targets:[a,b]},event=>events.push(event)),{complete:true,limited:false})
  assert.equal(events.length,2)
  const {stores}=await open()({})
  assert.deepEqual(stores.map(s=>[s.products[0].id,s.products[0].name]),[[draftId,a.storeId],[draftId,b.storeId]])
  assert.doesNotMatch(JSON.stringify(db.prepare('SELECT products FROM store_drafts').all()),/hidden/)
  assert.equal(calls.length,2)
})

test('编号重复和读取失败保留上次完整清单，确认平台清单为空后才清空',async t=>{
  const results=[{state:'ok',rows:[product]},{state:'ok',rows:[product,product]},{state:'network'},{state:'ok',rows:[]}]
  const {reader}=fixture(t,()=>results.shift())
  const first=(await reader(a)).store
  for(const state of ['incomplete','network']){
    const {store}=await reader(a)
    assert.equal(store.state,state)
    assert.equal(store.readAt,first.readAt)
    assert.deepEqual(store.products,first.products)
  }
  assert.deepEqual((await reader(a)).store.products,[])
})

test('仅可读取本店已获取的草稿，核对编号，过滤详情字段与图片地址',async t=>{
  const photo='https://img.kwcdn.com/item/1.jpg'
  const detail={...product,attributes:[{name:'材质',value:'玻璃',extra:'hidden'}],
    skus:[{code:'SKU',spec:'500g',price:1299,currency:'CNY',extra:'hidden'}],
    images:[photo,photo+'?token=hidden','https://img.kwcdn.com.example.org/p','javascript:alert(1)']}
  const {reader,calls,db}=fixture(t,(_,__,id)=>id?{state:'ok',detail}:{state:'ok',rows:[product]})
  await reader(a)
  await assert.rejects(reader({...b,draftId}),/草稿清单/)
  await assert.rejects(reader({...a,draftId:'1234'}),/草稿清单/)
  await assert.rejects(reader({...a,draftId,url:photo}),/参数无效/)
  assert.equal(calls.length,1)
  const result=await reader({...a,draftId})
  assert.deepEqual(calls.at(-1),[a.storeId,a.updated,draftId])
  assert.deepEqual(result.detail.images,[photo])
  assert.equal(result.detail.skus[0].price,1299)
  assert.doesNotMatch(JSON.stringify(result),/hidden/)
  assert.doesNotMatch(db.prepare('SELECT products FROM store_drafts').get().products,/SKU|kwcdn|玻璃/)
  detail.id='111'
  await assert.rejects(reader({...a,draftId}),/资料不完整/)
})

test('重新授权后隐藏旧清单，读取途中的授权变化或取消不会覆盖记录',async t=>{
  const controller=new AbortController()
  let onRead=()=>{}
  const {reader,shops}=fixture(t,()=>{onRead();return {state:'ok',rows:[product]}})
  await reader(a)
  onRead=()=>{shops[0].updated='2026-12-15T09:00:00Z'}
  await assert.rejects(reader({...a,draftId}),/授权已变更/)
  assert.equal((await reader({})).stores[0].state,'unread')
  await assert.rejects(reader(a),/授权已变更/)
  onRead=()=>controller.abort()
  await assert.rejects(reader(b,undefined,controller.signal),{name:'AbortError'})
  assert.equal((await reader({})).stores[1].state,'unread')
})
