import test from 'node:test'
import assert from 'node:assert/strict'
import {DatabaseSync} from 'node:sqlite'
import {readFileSync} from 'node:fs'
import {setupCatalog} from './catalog.mjs'

// 模拟早期 format 2 缓存。只使用内存库和已保存的快照。
process.env.TEST_DB='1'
const snapshots=JSON.parse(readFileSync(new URL('./platform-templates.json',import.meta.url),'utf8'))

function legacyFixture(t){
  const db=new DatabaseSync(':memory:')
  t.after(()=>db.close())
  const {catalog,save}=setupCatalog(db)
  db.exec('CREATE TABLE products(id INTEGER PRIMARY KEY, data TEXT, rev INTEGER)')
  const tpl=structuredClone(snapshots['20308'])
  Object.assign(tpl,{source:'temu',updated:101})
  for(const p of tpl.props){
    delete p.en
    delete p.important
    delete p.chooseTitle
    for(const v of p.values){
      delete v.en
      delete v.note
    }
  }
  const read=async ()=>{
    db.prepare('INSERT OR REPLACE INTO category_cache VALUES(?,?)').run('tpl:20308',JSON.stringify(tpl))
    return catalog({action:'template',cid:'20308'})
  }
  return {db,tpl,read,save}
}

test('同模板旧缓存补齐英文和提示，保留存档版本、中文值与选填品牌',async t=>{
  const {db,tpl,read,save}=legacyFixture(t)
  const result=await read()
  assert.equal(result.updated,tpl.updated)
  const [model,brand,material]=result.props
  assert.equal(model.en,'Model')
  assert.equal(model.values[0].en,'German')
  assert.ok(material.values.some(v=>v.note))
  assert.equal(brand.required,false)
  assert.equal(brand.en,'Brand')
  save({cid:'20308',version:tpl.updated,answers:{[model.key]:[model.values[0]]}})
  const saved=JSON.parse(db.prepare('SELECT data FROM products').get().data)
  assert.equal(saved.fields['类目属性'],'车型=德系')
  assert.deepEqual(saved.draft.answers[model.key],[{label:'德系',id:'32393'}])
})

test('属性选项或模板 ID 不一致时不套用旧快照',async t=>{
  const {tpl,read}=legacyFixture(t)
  tpl.props[0].values[0].label='新车型'
  const result=await read()
  assert.equal(result.props[0].values[0].label,'新车型')
  assert.equal(result.props[0].values[0].en,undefined)
  tpl.props[0].values[0].label='德系'
  tpl.templateId++
  assert.equal((await read()).props[0].en,undefined)
})
