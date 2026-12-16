import {spawn} from 'node:child_process'
import {mkdtemp, rm, writeFile} from 'node:fs/promises'
import {readFileSync,existsSync,renameSync} from 'node:fs'
import {tmpdir,networkInterfaces} from 'node:os'
import {join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {randomUUID} from 'node:crypto'
import {agreement} from './property-rules.mjs'

import {project,interpreter,runtimeError} from './python-runtime.mjs'
const helper=fileURLToPath(new URL('./workbook.py',import.meta.url))
const records=fileURLToPath(new URL('./catalog_records.py',import.meta.url))
const ledger=fileURLToPath(new URL('./draft_ledger.py',import.meta.url))
export const template=join(project,'上架入参表.xlsx')
export const check=(ok,message='请求参数有误')=>{ if(!ok) throw new Error(message) }
const staging=new Map()
const config=join(project,'图库目录.txt')
// 临时测试库绝不修改真实草稿箱的配置。
const configPath=process.env.TEST_DB?fileURLToPath(new URL(process.env.TEST_DB+'.images.txt',import.meta.url)):config
export function library(){
  return readFileSync(process.env.TEST_DB&&!existsSync(configPath)?config:configPath,'utf8').trim()
}
export async function configureLibrary({path,save,current}){
  check(typeof path==='string'&&path.length<=1024,'请输入中台主机可访问的图片目录')
  const info=await python({dir:'.',folder:path.trim().replace(/^"(.*)"$/,'$1')},'probe')
  if(save===true){
    const tmp=configPath+'.'+randomUUID()+'.tmp'
    try{
      await writeFile(tmp,info.path+'\n',{flag:'wx'})
      check(current===library(),'图片目录已经更改，请刷新后再保存')
      renameSync(tmp,configPath)
    }finally{await rm(tmp,{force:true})}
  }
  return info
}

export function init(db){
  db.exec('PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;'+
    'CREATE TABLE IF NOT EXISTS image_group_scans(folder TEXT PRIMARY KEY, snapshot TEXT NOT NULL);'+
    'CREATE TABLE IF NOT EXISTS image_group_thumbs(folder TEXT, name TEXT, signature TEXT NOT NULL, images TEXT NOT NULL, PRIMARY KEY(folder,name));'+
    'CREATE TABLE IF NOT EXISTS pending_brands(folder TEXT, name TEXT, signature TEXT NOT NULL, brand TEXT NOT NULL, PRIMARY KEY(folder,name));'+
    'CREATE TABLE IF NOT EXISTS imports(id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT, folder TEXT, date INTEGER, amount INTEGER, original BLOB);'+
    'CREATE TABLE IF NOT EXISTS media(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER REFERENCES products(id) ON DELETE CASCADE, path TEXT, mime TEXT, sku INTEGER, bytes BLOB);'+
    'CREATE INDEX IF NOT EXISTS media_owner ON media(owner);'+
    'CREATE TABLE IF NOT EXISTS source(owner INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE, code TEXT UNIQUE, batch INTEGER REFERENCES imports(id), thumb BLOB);')
}

export function transaction(db,fn){
  db.exec('BEGIN IMMEDIATE')
  try {const value=fn(); db.exec('COMMIT'); return value}
  catch(error){db.exec('ROLLBACK'); throw error}
}

export function python(job,action){
  return new Promise((resolve,reject)=>{
    if(action==='ledger')check(!process.env.TEST_DB,'测试库不读取真实的草稿上架明细')
    const query=['originals','listed','ledger'].includes(action)
    const script=action==='ledger'?ledger:query?records:helper
    const proc=spawn(interpreter,['-B','-X','utf8',script,project,job.dir,action],
      {windowsHide:true,timeout:query||action==='probe'?15000:action==='previews'?90000:600000})
    proc.stdin.on('error',()=>{})
    const networks=Object.values(networkInterfaces()).flat().filter(n=>!n.internal&&n.cidr).map(n=>n.cidr)
    proc.stdin.end(JSON.stringify(query?job.request:{folder:job.folder,groups:job.groups,known:job.known,networks}))
    let out=''
    proc.stdout.setEncoding('utf8').on('data',chunk=>{out+=chunk})
    proc.stderr.resume()
    proc.on('error',err=>reject(Error(runtimeError(err.code)||'无法启动文件解析器，请检查 temu-upload 虚拟环境')))
    proc.on('close',code=>{
      if(code!==0)return reject(Error(runtimeError(code)||(proc.killed?'中台处理超时，请稍后重试。':'中台数据处理程序异常退出，请检查 Python 环境和依赖包。')))
      try{
        const result=JSON.parse(out)
        if(result?.error){
          const row=job.rows?.[result.index]
          const prefix=row?'第 '+row.number+' 行 · '+row.fields['商品图片标识']+' · ':job.groups?.[result.index]?.group ? '图片组「'+job.groups[result.index].group+'」 · ':''
          reject(Error(prefix+result.error))
        }else resolve(result)
      }catch{reject(Error('没有获得有效的文件校验结果'))}
    })
  })
}

function clear(id){
  const job=staging.get(id)
  staging.delete(id)
  if(job)rm(job.dir,{recursive:true,force:true,maxRetries:3}).catch(()=>console.warn('暂存目录清理失败'))
}
setInterval(()=>{
  for(const [id,job] of staging)if(!job.busy && Date.now()-job.time>1800000)clear(id)
},60000).unref()

function unique(db,rows){
  const occupied=db.prepare('SELECT 1 FROM source WHERE code=?')
  const errors=rows.filter(r=>occupied.get(r.fields['商品标识'].toLowerCase()))
  if(errors.length)throw Error(errors.slice(0,12).map(r=>'第 '+r.number+' 行 · 商品标识「'+r.fields['商品标识']+'」已入库，请编辑原商品或更换标识').join('\n'))
}

export async function preview(db,user,filename,body){
  check(/\.xlsx$/i.test(filename)&&filename.length<=255,'请选择 .xlsx 上架入参表')
  const id=randomUUID()
  const job={dir:await mkdtemp(join(tmpdir(),'huichun-')),user,filename,folder:library(),busy:true}
  staging.set(id,job)
  try{
    await writeFile(join(job.dir,'input.xlsx'),body)
    const report=await python(job,'preview')
    job.rows=report.rows
    job.groups=report.groups
    check(job.folder===library(),'图片目录已更改，请重新选择 Excel')
    unique(db,job.rows)
    job.time=Date.now()
    job.busy=false
    return {id,folder:job.folder,rows:job.rows.map(({number,fields:f},i)=>({
      number,code:f['商品标识'],group:f['商品图片标识'],title:f['商品标题'],
      count:job.groups[i].count,error:job.groups[i].error
    }))}
  }catch(error){clear(id);throw error}
}

export function savePhotos(db,dir,owner,code,batch,index,images){
  const load=path=>readFileSync(join(dir,path))
  db.prepare('INSERT INTO source(owner,code,batch,thumb) VALUES(?,?,?,?)')
    .run(owner,code.toLowerCase(),batch,load(index+'.jpg'))
  const picture=db.prepare('INSERT INTO media(owner,path,mime,sku,bytes) VALUES(?,?,?,?,?)')
  for(const image of images)picture.run(owner,image.path,image.mime,Number(image.sku),load(image.snapshot))
}

function saveBatch(db,job,folder,groups){
  return transaction(db,()=>{
    unique(db,job.rows)
    const date=Date.now(), load=path=>readFileSync(join(job.dir,path))
    const batch=db.prepare('INSERT INTO imports(filename,folder,date,amount,original) VALUES(?,?,?,?,?)')
      .run(job.filename,folder,date,job.rows.length,load('input.xlsx')).lastInsertRowid
    const product=db.prepare('INSERT INTO products(data,rev) VALUES(?,1)')
    for(const [i,{number,fields}] of job.rows.entries()){
      const data={fields:{...fields,...agreement},number,batch,date,stores:[],code:fields['商品标识'],group:fields['商品图片标识'],
        title:fields['商品标题'],sku:fields['SKU编码']||'',price:fields['SKU价格(元)']||'',desc:fields['商品描述']||'',photos:groups[i].length}
      const owner=product.run(JSON.stringify(data)).lastInsertRowid
      savePhotos(db,job.dir,owner,data.code,batch,i,groups[i])
    }
    return {batch,count:job.rows.length}
  })
}

export async function handleJob(db,user,url){
  const id=url.searchParams.get('id'),job=staging.get(id)
  check(job && job.user===user,'导入预览已失效，请重新选择 Excel')
  check(!job.busy,'正在处理这批文件，请稍候')
  job.busy=true
  try{
    if(url.pathname==='/discard'){clear(id);return {}}
    check(job.folder===library(),'图片目录已更改，请重新选择 Excel')
    check(job.groups.every(g=>!g.error),'存在未匹配的图片，请更新后重新匹配')
    const groups=await python(job,'images')
    check(job.folder===library(),'图片目录已更改，请重新选择 Excel')
    check(Date.now()<user.expires,'登录已过期，请重新登录')
    const result=saveBatch(db,job,job.folder,groups)
    clear(id)
    return result
  }finally{job.busy=false;job.time=Date.now()}
}
