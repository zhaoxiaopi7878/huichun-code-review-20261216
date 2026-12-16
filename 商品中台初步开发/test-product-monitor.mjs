import test from 'node:test'
import assert from 'node:assert/strict'
import {DatabaseSync} from 'node:sqlite'
import {setupProductMonitor} from './product-monitor.mjs'

// 两个店名相同且 ID 超出 JS 安全整数范围，商品、款式和 SKU 编号也相同。
const updated='2026-12-14T07:00:00.000Z'
const nextVersion='2026-12-15T09:00:00.000Z'
const sku=(id,today,stock)=>({id,code:'S-'+id,spec:'蓝',today,stock,price:1234,currency:'CNY'})
const style=(changes={})=>({
  id:'90071992547409939',skc:'201',name:'车窗饰板',code:'K-1',category:'配件',
  status:100,secondary:null,week:12,total:125,createdAt:1780000000000,skus:[sku('301',2,16)],...changes
})

function fixture(t,read=()=>({state:'ok',rows:[style()]})){
  const db=new DatabaseSync(':memory:')
  t.after(()=>db.close())
  let now=Date.parse('2026-12-15T08:00:00Z')
  t.mock.method(Date,'now',()=>now)
  const shops=['90071992547409932','90071992547409933'].map(id=>({
    id,name:'同名店铺',alias:'demo',updated,state:'valid',checkedAt:now-1000
  }))
  const [a,b]=shops.map(({id})=>({storeId:id,updated}))
  const calls=[]
  const health=async payload=>{
    assert.deepEqual(payload,{})
    return {stores:structuredClone(shops)}
  }
  const open=()=>setupProductMonitor(db,health,async args=>{
    calls.push(args)
    return read(args[0])
  })
  return {db,monitor:open(),open,shops,a,b,calls,advance:ms=>{now+=ms}}
}

test('只读清单不访问平台，按店铺隔离同名商品，重开服务后保留结果',async t=>{
  const {monitor,open,a,b,calls}=fixture(t,id=>({
    state:'ok',rows:[style({total:id===a.storeId?125:199})]
  }))
  const initial=await monitor({})
  assert.deepEqual(initial.stores.map(s=>s.state),['unread','unread'])
  assert.deepEqual(calls,[])
  await monitor(a)
  await monitor(b)
  const {stores}=await open()({})
  assert.deepEqual(stores.map(s=>[s.id,s.products[0].id,s.products[0].total]),[
    [a.storeId,style().id,125],[b.storeId,style().id,199]
  ])
  assert.deepEqual(calls,[[a.storeId,updated],[b.storeId,updated]])
})

test('同一商品的累计销量只计一次，今日销量和实库存按 SKU 汇总，保留款式状态',async t=>{
  const {monitor,a}=fixture(t,()=>({state:'ok',rows:[
    style({skus:[sku('301',2,16),sku('302',3,0)]}),
    style({skc:'202',status:200,secondary:1,skus:[sku('303',1,8)]})
  ]}))
  const {store}=await monitor(a)
  assert.equal(store.state,'ok')
  assert.equal(store.products.length,1)
  const [p]=store.products
  assert.deepEqual([p.total,p.today,p.stock],[125,6,24])
  assert.equal(p.week,null)
  assert.deepEqual(p.styles.map(s=>s.week),[12,12])
  assert.deepEqual(p.styles.map(s=>[s.skc,s.status,s.skus.length]),[['201',100,2],['202',200,1]])
  assert.equal(p.styles[0].skus[0].price,1234)
})

test('部分 SKU 无数据时只合计已知值并标记不完整，同商品累计值冲突时不猜测',async t=>{
  const {monitor,a,b}=fixture(t,id=>({state:'ok',rows:id===a.storeId?
    [style({skus:[sku('301',0,null),sku('302',null,7)]})]:
    [style(),style({skc:'202',total:127,skus:[]})]
  }))
  const [p]=(await monitor(a)).store.products
  assert.deepEqual([p.today,p.todayPartial,p.stock,p.stockPartial,p.week],[0,true,7,true,12])
  const [q]=(await monitor(b)).store.products
  assert.deepEqual([q.today,q.todayPartial,q.stock,q.stockPartial,q.total],[2,true,16,true,null])
})

test('销量和库存缺失时保持未知，已知为零的字段仍是零',async t=>{
  const {monitor,a,b}=fixture(t,id=>({state:'ok',rows:[id===a.storeId?
    style({status:0,week:null,total:null,skus:[sku('301',null,null)]}):
    style({week:0,total:0,skus:[sku('301',0,0)]})
  ]}))
  for(const [input,expected] of [[a,null],[b,0]]){
    const [p]=(await monitor(input)).store.products
    for(const field of ['today','week','total','stock'])assert.equal(p[field],expected,field)
  }
})

test('只保存、返回白名单字段，忽略平台额外字段与原始错误',async t=>{
  const marker='PRIVATE_RESPONSE_FIELD'
  const {monitor,db,a,b}=fixture(t,id=>id===a.storeId?
    {state:'ok',extra:marker,rows:[style({extra:marker,skus:[{...sku('301',0,0),extra:marker}]})]}:
    {state:'network',detail:marker})
  for(const input of [a,b,{}])assert.ok(!JSON.stringify(await monitor(input)).includes(marker))
  assert.ok(!db.serialize().includes(marker))
})

test('拒绝失效授权、未知店铺、旧版本和额外参数',async t=>{
  const {monitor,shops,a,b,calls}=fixture(t)
  shops[0].state='expired'
  assert.equal((await monitor({})).stores[0].blocked,true)
  for(const payload of [a,{...b,storeId:'12'},{...b,updated:nextVersion},{...b,extra:'x'},{storeId:b.storeId}]){
    await assert.rejects(monitor(payload))
  }
  assert.deepEqual(calls,[])
})

test('授权轮换后隔离旧快照，读取中轮换则丢弃本轮结果',async t=>{
  const {monitor,shops,a,b}=fixture(t,id=>{
    if(id===b.storeId)shops[1].updated=nextVersion
    return {state:'ok',rows:[style()]}
  })
  await monitor(a)
  shops[0].updated=nextVersion
  await assert.rejects(monitor(b))
  for(const shop of (await monitor({})).stores){
    assert.equal(shop.state,'unread')
    assert.deepEqual(shop.products,[])
  }
  // 即使切回原绑定，也不能看到已判为过期的在途读取。
  shops[1].updated=updated
  assert.deepEqual((await monitor({})).stores[1].products,[])
})

test('更新失败保留最近成功快照，成功读到空店才清空',async t=>{
  const replies=[{state:'ok',rows:[style()]},{state:'network'},{state:'incomplete'},{state:'ok',rows:[]}]
  const {monitor,a,advance}=fixture(t,()=>replies.shift())
  const first=(await monitor(a)).store
  assert.ok(first.readAt)
  for(const state of ['network','incomplete']){
    advance(31000)
    const {store}=await monitor(a)
    assert.equal(store.state,state)
    assert.ok(store.attemptedAt>first.readAt)
    assert.equal(store.readAt,first.readAt)
    assert.deepEqual((await monitor({})).stores[0].products,first.products)
  }
  advance(31000)
  const {store}=await monitor(a)
  assert.equal(store.state,'ok')
  assert.ok(store.readAt>first.readAt)
  assert.deepEqual(store.products,[])
})

test('拒绝重复款式或 SKU，以最近成功快照为基准比较同款状态和商品销量',async t=>{
  const initial=style({status:200,secondary:1})
  const changed=style({status:200,secondary:2,total:134})
  const rounds=[
    [initial],
    [style(),style({skus:[sku('302',1,4)]})],
    [style(),style({skc:'202'})],
    [changed],[changed]
  ]
  const {monitor,a,advance}=fixture(t,()=>({state:'ok',rows:rounds.shift()}))
  const first=(await monitor(a)).store
  for(let i=0;i<2;i++){
    advance(31000)
    const {store}=await monitor(a)
    assert.equal(store.state,'incomplete')
    assert.deepEqual(store.products,first.products)
  }
  advance(31000)
  const {store}=await monitor(a)
  assert.equal(store.previousAt,first.readAt)
  assert.equal(store.products[0].previousTotal,125)
  assert.deepEqual(store.products[0].styles[0].previous,{status:200,secondary:1})
  advance(31000)
  const next=(await monitor(a)).store
  assert.equal(next.previousAt,store.readAt)
  assert.equal(next.products[0].previousTotal,134)
  assert.equal(next.products[0].styles[0].previous,undefined)
})

test('不同店铺可同时读取，拒绝同店并发，同店 30 秒内不重复请求',async t=>{
  const pending=Promise.withResolvers()
  const {monitor,a,b,calls,advance,shops}=fixture(t,()=>pending.promise)
  shops.push({...shops[0],id:'123'})
  const first=monitor(a)
  await assert.rejects(monitor(a),/这家店铺/)
  const second=monitor(b)
  const third=monitor({...a,storeId:'123'})
  pending.resolve({state:'ok',rows:[style()]})
  await Promise.all([first,second,third])
  advance(29000)
  await assert.rejects(monitor(a))
  assert.equal(calls.length,3)
  advance(2000)
  await monitor(a)
  assert.equal(calls.length,4)
})

test('平台限流时暂停其他店铺请求',async t=>{
  const {monitor,a,b,calls}=fixture(t,()=>({state:'limited'}))
  assert.equal((await monitor(a)).store.state,'limited')
  await assert.rejects(monitor(b))
  assert.equal(calls.length,1)
})

test('50 家不同店铺可全部同时进入读取，先完成的店铺先回传并独立落库',async t=>{
  const gates=new Map()
  const {shops,monitor,calls,a}=fixture(t,id=>{
    const gate=Promise.withResolvers()
    gates.set(id,gate)
    return gate.promise
  })
  for(let i=2;i<50;i++)shops.push({...shops[0],id:String(1000+i)})
  const targets=shops.map(({id,updated})=>({storeId:id,updated}))
  const events=[]
  const task=monitor({targets},event=>events.push(event))
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(gates.size,50)
  assert.equal(calls.length,50)
  await assert.rejects(monitor(a),/正在读取/)
  const last=shops.at(-1)
  gates.get(last.id).resolve({state:'ok',rows:[style({total:999})]})
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(events.length,1)
  assert.equal(events[0].store.id,last.id)
  const {stores}=await monitor({})
  assert.equal(stores.at(-1).products[0].total,999)
  assert.equal(stores[0].state,'unread')
  for(const gate of gates.values())gate.resolve({state:'ok',rows:[]})
  assert.deepEqual(await task,{complete:true,limited:false})
  assert.equal(events.length,50)
  assert.equal(new Set(events.map(e=>e.store.id)).size,50)
})

test('重复目标不启动任务，批量停止后未完成的店铺不保存半份数据',async t=>{
  const gate=Promise.withResolvers()
  const {monitor,calls,a,b}=fixture(t,()=>gate.promise)
  const events=[]
  await assert.rejects(monitor({targets:[a,b,a]},()=>{}),/清单无效/)
  assert.equal(calls.length,0)
  const controller=new AbortController()
  const task=monitor({targets:[a,b]},e=>events.push(e),controller.signal)
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(calls.length,2)
  controller.abort()
  gate.resolve({state:'ok',rows:[style()]})
  await task
  assert.equal(events.length,0)
  assert.ok((await monitor({})).stores.every(s=>!s.readAt&&!s.attemptedAt))
})

test('实时发现登录失效后跳过该店，直到新的授权检测通过',async t=>{
  const {monitor,shops,a,advance,calls}=fixture(t,()=>({state:calls.length===1?'expired':'ok',rows:[]}))
  const {store}=await monitor(a)
  assert.equal(store.blocked,true)
  assert.equal(store.health,'expired')
  advance(31000)
  await assert.rejects(monitor(a))
  assert.equal(calls.length,1)
  shops[0].checkedAt=Date.now()
  assert.equal((await monitor(a)).store.state,'ok')
})
