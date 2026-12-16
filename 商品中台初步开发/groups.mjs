import {mkdtemp,rm} from 'node:fs/promises'
import {readFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join,win32} from 'node:path'
import {check,library,python,savePhotos,transaction} from './imports.mjs'
import {brandValue,withBrand,agreement} from './property-rules.mjs'

// The original library is optional. A view can expose the same columns as a table.
async function originals(db,rows){
  const byCode=new Map()
  const codes=[...new Set(rows.map(r=>r.originalCode).filter(Boolean))]
  if(!process.env.TEST_DB){
    const matches=await python({dir:'.',request:codes},'originals')
    if(!matches)return null
    for(const row of matches)byCode.set(row.code,byCode.has(row.code)?{error:'原品码重复'}:row)
    return byCode
  }
  // Test servers get their own database and never query a production original.
  if(!db.prepare("SELECT 1 FROM sqlite_master WHERE name='原品库' AND type IN ('table','view')").get())return null
  try{
    const hasName=db.prepare('PRAGMA table_info(原品库)').all().some(c=>c.name==='原品名')
    const find=db.prepare('SELECT 类目ID AS cid, 类目属性 AS attributes,'+(hasName?'原品名':'NULL')+' AS originalName FROM 原品库 WHERE 原品码 COLLATE BINARY=? LIMIT 2')
    for(const code of codes){
      const matches=find.all(code)
      byCode.set(code,matches.length>1?{error:'原品码重复'}:matches[0])
    }
  }catch{
    throw Error('无法读取原品库，请检查原品码、类目ID 和类目属性字段')
  }
  return byCode
}

const key=path=>win32.normalize(path).replace(/\\+$/,'').toLowerCase()
function savedGroups(db,folder){
  const saved=new Map()
  const records=db.prepare(`SELECT p.id, p.rev, json_extract(p.data,'$.group') AS name,
    json_extract(p.data,'$.brand') AS brand, json_extract(p.data,'$.manualBrand') AS manualBrand,
    json_extract(p.data,'$.draft') AS draft, json_extract(p.data,'$.fields.类目属性') AS attributes,
    coalesce(json_extract(p.data,'$.sourceFolder'), i.folder) AS root
    FROM products p LEFT JOIN imports i ON i.id=json_extract(p.data,'$.batch')
    WHERE json_extract(p.data,'$.group') IS NOT NULL`).all()
  for(const {root,name,id,rev,draft,attributes,brand,manualBrand} of records){
    if(root&&key(root)===key(folder))saved.set(name.toLowerCase(),{id,rev,draft:JSON.parse(draft),attributes,brand,manualBrand})
  }
  return saved
}

function match(row,byCode,editor){
  const source=byCode?.get(row.originalCode)
  const attributes=withBrand(String(source?.attributes??'').trim(),row.manualBrand??row.brand,row.manualBrand!=null)
  const draft=source?.cid?editor.prefill(String(source.cid).trim(),attributes):null
  const status=!row.originalCode?'缺少原品码':!byCode?'待匹配':!source?'未匹配到原品':
    source.error||(!draft?'待核对类目':'已匹配')
  return {status,attributes,draft,originalName:String(source?.originalName||''),brand:row.manualBrand??(brandValue(attributes)||row.brand)}
}

function displayRow(row,byCode,editor,record,pending){
  const manualBrand=record?record.manualBrand:pending?.signature===row.signature?pending.brand:undefined
  const info=match({...row,manualBrand},byCode,editor)
  const draft=record?.draft||info.draft
  const attributes=record?.draft?record.attributes:info.attributes
  const brand=record?.draft?(brandValue(attributes)||record.brand||''):
    manualBrand??((info.draft&&info.brand)||brandValue(record?.attributes)||info.brand)
  return {...row,brand,manualBrand,status:info.status,originalName:info.originalName,cid:draft?.cid,path:draft?.path,
    countFilled:draft?.count,attributes,saved:record&&{id:record.id,rev:record.rev}}
}

// A row saved before the library was available can still be matched when opened.
// Only return a suggestion. The existing product remains intact until the user saves.
export async function suggestOriginal(db,product,editor){
  if(!product.sourceFolder||!product.originalCode||product.draft)return product
  const byCode=await originals(db,[product]).catch(()=>null)
  const {draft,attributes,originalName,brand}=match(product,byCode,editor)
  if(!draft)return product
  return {...product,brand,originalName:originalName||product.originalName,fields:{...product.fields,'类目路径':draft.path,'类目属性':attributes}}
}

function selection(payload,limit){
  const groups=payload.groups
  check(Array.isArray(groups)&&groups.length&&groups.length<=limit,'请选择本页的图片组')
  const seen=new Set()
  return groups.map(({group,signature,index,manualBrand=''})=>{
    check(typeof group==='string'&&group===group.trim()&&group.length<=255&&typeof signature==='string'&&/^[a-f0-9]{64}$/.test(signature),'请重新读取文件夹图片组')
    check(!seen.has(group.toLowerCase()),'重复的图片组')
    seen.add(group.toLowerCase())
    if(index!==undefined){
      check(groups.length===1&&Number.isInteger(index)&&index>=0&&index<200)
      return {group,signature,index}
    }
    return {group,signature,manualBrand}
  })
}

// Folder contents and original matches stay fixed until an explicit read. Product
// edits, deletions and revisions are independent and must reflect the local DB.
function groupList(db,folder,editor,snapshot){
  if(!snapshot)return {folder,readAt:null,skipped:[],rows:[]}
  const {readAt,skipped,rows,sources,libraryError}=snapshot
  const byCode=sources?new Map(sources):null
  const saved=savedGroups(db,folder)
  const pending=new Map(db.prepare('SELECT name,signature,brand FROM pending_brands WHERE folder=?').all(key(folder)).map(r=>[r.name,r]))
  return {folder,readAt,skipped,connected:!!byCode,libraryError,rows:rows.map(row=>{
    const name=row.group.toLowerCase()
    return displayRow(row,byCode,editor,saved.get(name),pending.get(name))
  })}
}

const scanning=new Map()
async function scanGroups(db,folder,editor,verify){
  const root=key(folder)
  const known=new Map(db.prepare('SELECT name,signature FROM image_group_thumbs WHERE folder=?').all(root).map(r=>[r.name,r.signature]))
  const dir=await mkdtemp(join(tmpdir(),'huichun-groups-'))
  try{
    const found=await python({dir,folder,known:Object.fromEntries(known)},'discover')
    verify()
    const skipped=found.filter(g=>g.error)
    const rows=found.filter(g=>!g.error)
    let byCode,libraryError
    try{byCode=await originals(db,rows)}catch(e){libraryError=e.message}
    verify()
    // Publish the list and its thumbnails together, including a successful empty read.
    return transaction(db,()=>{
      const put=db.prepare('INSERT OR REPLACE INTO image_group_thumbs(folder,name,signature,images) VALUES(?,?,?,?)')
      const remove=db.prepare('DELETE FROM image_group_thumbs WHERE folder=? AND name=?')
      for(const row of rows){
        if(row.thumbIndex!==undefined){
          put.run(root,row.group,row.signature,readFileSync(join(dir,row.thumbIndex+'.json'),'ascii'))
          delete row.thumbIndex
        }
        if(!row.previewError)known.delete(row.group)
      }
      for(const name of known.keys())remove.run(root,name)
      const snapshot={readAt:Date.now(),rows,skipped,sources:byCode?[...byCode]:null,libraryError}
      db.prepare('INSERT OR REPLACE INTO image_group_scans(folder,snapshot) VALUES(?,?)').run(root,JSON.stringify(snapshot))
      return groupList(db,folder,editor,snapshot)
    })
  }finally{
    await rm(dir,{recursive:true,force:true,maxRetries:3}).catch(()=>console.warn('暂存缩略图清理失败'))
  }
}

export async function imageGroups(db,user,editor,payload){
  const folder=library(),root=key(folder)
  function verify(){
    check(folder===library()&&payload.folder===folder,'图片目录已更改，请刷新页面后重新读取')
    check(user.expires>Date.now(),'登录已过期，请重新登录')
  }
  if(payload.action==='cached'){
    // A user may have left this page during a manual read and already returned.
    if(scanning.has(root))await scanning.get(root).catch(()=>{})
    check(user.expires>Date.now(),'登录已过期，请重新登录')
    const current=library()
    const cached=db.prepare('SELECT snapshot FROM image_group_scans WHERE folder=?').get(key(current))
    return groupList(db,current,editor,cached&&JSON.parse(cached.snapshot))
  }
  verify()
  if(payload.action==='scan'){
    check(!scanning.has(root),'正在读取该目录，请稍候再查看')
    const job=scanGroups(db,folder,editor,verify)
    scanning.set(root,job)
    try{return await job}finally{scanning.delete(root)}
  }
  const groups=selection(payload,15)
  if(payload.action==='thumbnails'){
    const lookup=db.prepare('SELECT images FROM image_group_thumbs WHERE folder=? AND name=? AND signature=?')
    return groups.map(({group,signature})=>{
      const row=lookup.get(root,group,signature)
      return row?{images:JSON.parse(row.images)}:{error:'图片组已更新，请刷新页面'}
    })
  }
  if(payload.action==='preview'){
    check(groups.length===1&&groups[0].index!==undefined)
    const result=await python({dir:'.',folder,groups},'previews')
    verify()
    return result
  }
  function pendingBrand(group){
    const stored=db.prepare('SELECT brand FROM pending_brands WHERE folder=? AND name=? AND signature=?')
      .get(key(folder),group.group.toLowerCase(),group.signature)
    const brand=stored?.brand||''
    check(brand===group.manualBrand,'品牌已变动，请刷新页面后再操作')
    return brand
  }
  check(payload.action==='add')
  if(payload.edit!==undefined)check(groups.length===1&&payload.edit&&typeof payload.edit==='object')
  function unique(){
    const saved=savedGroups(db,folder)
    for(const {group} of groups)check(!saved.has(group.toLowerCase()),'图片组「'+group+'」已加入预上架，请刷新页面')
  }
  unique()
  const dir=await mkdtemp(join(tmpdir(),'huichun-photos-'))
  try{
    const snapshots=await python({dir,folder,groups},'snapshot')
    const byCode=await originals(db,snapshots).catch(()=>null)
    verify()
    return transaction(db,()=>{
      unique()
      const insert=db.prepare('INSERT INTO products(data,rev) VALUES(?,1)')
      return snapshots.map(({images,warning,...row},index)=>{
        row.manualBrand=pendingBrand(groups[index])||undefined
        const {draft,attributes,originalName,brand}=match(row,byCode,editor)
        row.brand=brand
        const code='HC-'+crypto.randomUUID().slice(0,8).toUpperCase()
        const fields={...agreement,'商品标识':code,'商品图片标识':row.group,'商品标题':row.title,'原品码':row.originalCode,
          '类目路径':draft?.path||'','类目属性':attributes}
        const data={...row,code,fields,chineseName:row.title,originalName,sourceFolder:folder,photos:images.length,stores:[],sku:'',price:'',desc:'',
          date:Date.now(),draft:draft?.source?draft:undefined}
        const id=insert.run(JSON.stringify(data)).lastInsertRowid
        const result=payload.edit?editor.save({...payload.edit,id,rev:1}):{id,rev:1}
        savePhotos(db,dir,id,code,null,index,images)
        db.prepare('DELETE FROM pending_brands WHERE folder=? AND name=?').run(key(folder),row.group.toLowerCase())
        return result
      })
    })
  }finally{
    await rm(dir,{recursive:true,force:true,maxRetries:3}).catch(()=>console.warn('暂存图片清理失败'))
  }
}
