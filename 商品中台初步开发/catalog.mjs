import {readFileSync} from 'node:fs'
import {execFile} from 'node:child_process'
import {interpreter,runtimeError} from './python-runtime.mjs'
import {fileURLToPath} from 'node:url'
import {promisify} from 'node:util'
import {active,options,fromText,detailNames,specNumber,specLimitError,detailError,volumeCm3,isBrand,brandValue,withBrand,brandChoice,
  agreement,logisticsError,normalizeLogistics,propertyLimit} from './property-rules.mjs'
import {check} from './imports.mjs'

const data=JSON.parse(readFileSync(new URL('./catalog.json',import.meta.url),'utf8'))
const snapshots=JSON.parse(readFileSync(new URL('./platform-templates.json',import.meta.url),'utf8'))
// 旧版 format 2 缓存没有展示文案。仅文案变化不应让正在编辑的草稿失效。
const hasLabels=tpl=>typeof tpl.props[0]?.important==='boolean'
const propertyRules=props=>JSON.stringify(props,function(key,value){
  if(key==='en'||key==='important'||key==='chooseTitle'||(key==='note'&&Object.hasOwn(this,'label')))return
  return value
})
const run=promisify(execFile)
const pending=new Map()
async function fetchData(kind,id){
  const key=kind+':'+id
  if(!pending.has(key)){
    const task=run(interpreter,['-B','-X','utf8',fileURLToPath(new URL('./catalog.py',import.meta.url)),kind,id],
      {encoding:'utf8',windowsHide:true,timeout:13000,maxBuffer:8*1024*1024})
      .then(({stdout})=>JSON.parse(stdout))
      .catch(err=>({error:runtimeError(err.code)||'读取 Temu 超时或服务不可用，请检查主机网络。'}))
      .finally(()=>pending.delete(key))
    pending.set(key,task)
  }
  const res=await pending.get(key)
  check(!res.error,res.error)
  return res.data
}

export function setupCatalog(db){
  db.exec('CREATE TABLE IF NOT EXISTS category_cache(key TEXT PRIMARY KEY, content TEXT)')
  const put=db.prepare('INSERT OR REPLACE INTO category_cache(key,content) VALUES(?,?)')
  const read=db.prepare('SELECT content FROM category_cache WHERE key=?')
  const cached=k=>JSON.parse(read.get(k)?.content||'null')
  const cats=new Map(data.cats.map(c=>[c.id,c]))
  for(const r of db.prepare("SELECT content FROM category_cache WHERE key LIKE 'cat:%'").all()){
    const node=JSON.parse(r.content)
    if(node.leaf)cats.set(node.id,node)
  }
  function template(cid){
    const stored=cached('tpl:'+cid)
    // 旧缓存未保存规格上限。优先更新，离线时仅复用相同模板的已核实快照。
    const snapshot=snapshots[cid]
    if(stored?.format===2&&snapshot&&snapshot.templateId===stored.templateId){
      // 只在属性、选项及联动规则完全一致时复用快照的英文名和提示。
      if(!hasLabels(stored)&&propertyRules(stored.props)===propertyRules(snapshot.props))stored.props=snapshot.props
      if(!Object.hasOwn(stored,'inputMaxSpecNum'))return {...snapshot,...stored,checked:0}
    }
    if(stored?.format===2)return stored
    return snapshot||stored||data.templates[cid]
  }
  function brandOptions(cid,tpl){
    const brand=tpl.props.find(p=>isBrand(p.name))
    if(brand?.free&&!brand.values.length){
      // The category response often omits brand choices. Keep historical suggestions editable.
      const known=data.templates[cid]?.props.find(p=>isBrand(p.name))
      if(known?.values.length)return {...tpl,props:tpl.props.map(p=>p===brand?{...p,values:known.values}:p)}
    }
    return tpl
  }
  function prefill(cid,text){
    const category=cats.get(cid)
    if(!category)return null
    const tpl=template(cid)
    const answers=tpl?fromText(tpl.props,text):{}
    return {cid,answers,path:category.path.join(' > '),source:tpl?.source||'',count:Object.keys(answers).length}
  }
  async function catalog({action,cid,refresh}){
    if(action==='list')return {cats:[...cats.values()]}
    if(action==='children'){
      const parent=cid==='0'?{path:[]}:cached('cat:'+cid)
      check(parent&&!parent.leaf&&/^\d+$/.test(cid),'请选择有效父类目')
      const nodes=await fetchData('children',cid)
      for(const node of nodes){
        node.path=[...parent.path,node.name]
        put.run('cat:'+node.id,JSON.stringify(node))
        if(node.leaf)cats.set(node.id,node)
      }
      return {nodes}
    }
    if(action==='limits'){
      check(cats.has(cid),'请选择末级类目')
      const limits=cached('limits:'+cid)
      if(limits||process.env.TEST_DB)return limits||{angleExempt:false}
      const result=await fetchData('limits',cid)
      put.run('limits:'+cid,JSON.stringify(result))
      return result
    }
    check(action==='template'&&cats.has(cid),'请选择末级类目')
    let tpl=template(cid)
    // Historical products only show what was filled in. Request the actual template
    // once per leaf and use a local fallback only when that request fails.
    if(!process.env.TEST_DB&&(refresh||tpl?.source!=='temu'||tpl.format!==2||
      !hasLabels(tpl)||!Object.hasOwn(tpl,'inputMaxSpecNum')||Date.now()-(tpl.checked??tpl.updated??0)>86400000)){
      let fresh
      try{
        fresh=await fetchData('template',cid)
        check(fresh?.props?.length,'该类目暂时没有可用模板')
      }catch(error){
        if(refresh||!tpl)throw error
        return {...brandOptions(cid,tpl),fallback:error.message}
      }
      const prior=cached('tpl:'+cid)
      const same=prior?.format===2&&prior.templateId===fresh.templateId&&
        prior.inputMaxSpecNum===fresh.inputMaxSpecNum&&prior.singleSpecValueNum===fresh.singleSpecValueNum&&
        prior.chooseAllQualifySpec===fresh.chooseAllQualifySpec&&propertyRules(prior.props)===propertyRules(fresh.props)
      tpl=same?
        {...fresh,updated:prior.updated,checked:Date.now()}:{...fresh,updated:Date.now()}
      put.run('tpl:'+cid,JSON.stringify(tpl))
    }
    check(tpl,'该类目暂时没有可用模板')
    return brandOptions(cid,tpl)
  }
  function applyCategory(next,{cid,answers,version},brand){
    const category=cats.get(cid)
    check(category,'请选择有效的末级类目')
    const raw=template(cid)
    check(raw&&version===(raw.updated||raw.source),'模板已经变化，请刷新属性后保存')
    const error=specLimitError(next.fields,raw)
    check(!error,error)
    const tpl=brandOptions(cid,raw)
    check(answers&&typeof answers==='object'&&!Array.isArray(answers),'商品属性格式错误')
    const brandProp=active(tpl.props,answers).find(p=>isBrand(p.name))
    if(brandProp&&brand!==undefined){
      const choice=brandChoice(brandProp,answers,brand)
      check(!brand||choice,'请从当前类目支持的品牌中选择')
      answers={...answers}
      if(choice)answers[brandProp.key]=[choice]
      else delete answers[brandProp.key]
    }
    const props=active(tpl.props,answers)
    check(Object.keys(answers).every(key=>props.some(p=>p.key===key)),'存在不适用的属性，请重新选择')
    const accepted={},pairs=[]
    for(const p of props){
      if(!Object.hasOwn(answers,p.key))continue
      const values=answers[p.key]
      check(Array.isArray(values)&&values.length>0&&values.length<=p.max,'请检查属性选择数量')
      const choices=options(p,answers)
      const seen=new Set()
      accepted[p.key]=values.map(v=>{
        check(typeof v?.label==='string'&&v.label.trim()&&v.label.length<=propertyLimit(p)&&!/[\r\n]/.test(v.label)&&!seen.has(v.label),'请检查属性值')
        const match=choices.find(o=>o.id===v.id&&o.label===v.label)
        check(match||(p.free&&v.id===''),'属性值不在当前选项中，请重新选择')
        seen.add(v.label)
        pairs.push(p.name+'='+v.label)
        return {label:v.label,id:v.id}
      })
    }
    const path=category.path.join(' > ')
    if(!next.title)next.title=category.path.at(-1)
    next.fields={...next.fields,'类目路径':path,'类目属性':pairs.join('\n')}
    next.draft={cid,answers:accepted,path,source:tpl.source,count:Object.keys(accepted).length}
    if(brandProp){
      next.brand=brandValue(next.fields['类目属性'])
      if(brand!==undefined)next.manualBrand=next.brand
    }
  }
  function validateSpecs(fields,cid){
    // 旧的表格导入商品可能只记录了类目路径。
    if(!cid&&fields['叶子类目ID'])cid=String(fields['叶子类目ID'])
    if(!cid&&fields['类目路径']){
      const path=fields['类目路径'].split(/\s*[>＞]\s*/).join(' > ')
      cid=[...cats.values()].find(c=>c.path.join(' > ')===path)?.id
    }
    if(cid){
      const error=specLimitError(fields,template(cid))
      check(!error,error)
    }
  }
  function save(payload){
    let {id,rev,details={}}=payload
    const old=id?db.prepare('SELECT data,rev FROM products WHERE id=?').get(id):null
    if(id)check(old&&old.rev===rev,'商品已变动，请刷新后再编辑')
    const next=old?JSON.parse(old.data):{sku:'',price:'',desc:'',stores:[],photos:0}
    check(details&&typeof details==='object'&&!Array.isArray(details),'商品资料格式错误')
    next.fields??={}
    let brand
    for(const [name,raw] of Object.entries(details)){
      check((detailNames.includes(name)||specNumber(name)>0)&&typeof raw==='string','商品字段无效')
      const value=raw.trim()
      const error=detailError(name,value)
      check(!error,error)
      if(name==='品牌'){
        brand=next.brand=next.manualBrand=value
        if(!payload.cid)next.fields['类目属性']=withBrand(next.fields['类目属性']||'',value,true)
        continue
      }
      if(value)next.fields[name]=value
      else delete next.fields[name]
    }
    const exempt=payload.cid&&cached('limits:'+payload.cid)?.angleExempt===true
    const issue=logisticsError(next.fields,exempt)
    check(!issue,issue?.[1])
    normalizeLogistics(next.fields,exempt)
    Object.assign(next.fields,agreement)
    if(payload.cid)applyCategory(next,payload,brand)
    else{
      check(!next.draft,'请选择有效的末级类目')
      validateSpecs(next.fields)
    }
    if(old&&Object.hasOwn(details,'商品标题'))check(next.fields['商品标题'],'请填写商品标题')
    next.title=next.fields['商品标题']||next.title
    check(next.title?.trim(),'请填写商品标题或选择商品类目')
    next.fields['商品标题']=next.title
    for(const [key,name] of [['sku','SKU编码'],['price','SKU价格(元)'],['desc','商品描述']]){
      if(Object.hasOwn(details,name))next[key]=next.fields[name]||''
    }
    const volume=volumeCm3(next.fields)
    if(volume)next.fields['体积(cm³)']=volume
    else delete next.fields['体积(cm³)']
    next.date=Date.now()
    if(old)db.prepare('UPDATE products SET data=?,rev=rev+1 WHERE id=?').run(JSON.stringify(next),id)
    else{
      next.manual=true
      next.code='HC-'+crypto.randomUUID().slice(0,8).toUpperCase()
      id=db.prepare('INSERT INTO products(data,rev) VALUES(?,1)').run(JSON.stringify(next)).lastInsertRowid
    }
    return {id,rev:old?old.rev+1:1,draft:next.draft,brand:next.brand}
  }
  return {catalog,save,prefill,validateSpecs}
}
