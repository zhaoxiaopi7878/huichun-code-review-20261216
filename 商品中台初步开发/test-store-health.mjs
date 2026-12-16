import test from 'node:test'
import assert from 'node:assert/strict'
import {DatabaseSync} from 'node:sqlite'
import {setupStoreHealth} from './store-health.mjs'

function harness(t, state){
  const db=new DatabaseSync(':memory:')
  t.after(()=>db.close())
  const s={id:'90071992547409931',name:'测试店',alias:'demo',updated:'2026-12-14T07:00:00.000Z'}
  const input={storeId:s.id,updated:s.updated}
  let calls=0
  const view=setupStoreHealth(db,async args=>{
    if(!args.length)return {stores:[{...s,other:'private'}]}
    calls++
    assert.deepEqual(args,[input.storeId,input.updated])
    return {state:await state(s),details:'private'}
  })
  return {db,s,input,view,count:()=>calls}
}

test('results belong to one binding version, private fields stripped',async t=>{
  const {db,s,input,view,count}=harness(t,()=> 'denied')
  const [initial]=(await view({})).stores
  assert.equal(initial.state,'unchecked')
  assert.equal(count(),0)
  const result=await view(input)
  assert.equal(result.stores[0].state,'denied')
  assert.ok(result.stores[0].checkedAt)
  assert.ok(!JSON.stringify(result).includes('private'))
  assert.deepEqual(await view({}),result)
  await assert.rejects(view(input),/刚刚/)
  assert.equal(count(),1)
  s.updated='2026-12-14T09:00:00.000Z'
  assert.equal((await view({})).stores[0].state,'unchecked')
  await assert.rejects(view(input),/授权已更新/)
  assert.equal(db.prepare('SELECT count(*) n FROM store_health').get().n,1)
})
test('rotation mid-check drops the result',async t=>{
  const {view,input,db}=harness(t,s=>{s.updated='2026-12-15T10:00:00Z';return 'valid'})
  assert.equal((await view(input)).stale,true)
  assert.equal(db.prepare('SELECT count(*) n FROM store_health').get().n,0)
})
test('no arbitrary inputs and only one in-flight check',async t=>{
  const {view,input,count}=harness(t,()=> 'valid')
  for(const p of [{storeId:'11',updated:input.updated},{...input,extra:'x'},{storeId:'bad'},[1]]){
    await assert.rejects(view(p))
  }
  assert.equal(count(),0)
  const first=view(input)
  await assert.rejects(view(input),/正在检测/)
  await first
  assert.equal(count(),1)
})
