// 临时副本、空白 SQLite 和模拟接口。测试不读取生产明细，也不连接 Temu。
import test from 'node:test'
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {createServer} from 'node:net'
import {spawn} from 'node:child_process'
import {once} from 'node:events'
import {copyFile, mkdir, mkdtemp, readdir, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {interpreter} from './python-runtime.mjs'

const credentials={name:'ledger-check',password:'test-password'}
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64')
const digest=createHash('sha256').update(png).digest('hex')

async function run(t,{monitor=false,isolated=false}={}){
  const cwd=await mkdtemp(join(tmpdir(),'hub-ledger-'))
  let server
  t.after(async()=>{
    if(server&&server.exitCode===null){
      const exited=once(server,'exit')
      server.kill()
      await exited
    }
    await rm(cwd,{recursive:true,force:true,maxRetries:3})
  })
  for(const name of await readdir(import.meta.dirname)){
    if(name.endsWith('.mjs')&&!name.startsWith('test'))await copyFile(join(import.meta.dirname,name),join(cwd,name))
  }
  const write=(name,data)=>writeFile(join(cwd,name),data)
  await write('catalog.json','{"cats":[],"templates":{}}')
  await write('platform-templates.json','{}')
  await write('图库目录.txt',cwd)
  await write('draft-ledger.css','/* mock */')
  await write('draft-ledger-view.mjs','// mock')
  await write('python-runtime.mjs','export const interpreter='+JSON.stringify(interpreter)+
    ',project=import.meta.dirname,checkRuntime=async()=>{},runtimeError=()=>""')
  await write('draft_ledger.py',[
    'import json, sys',
    'assert sys.argv[2:]==[".","ledger"]',
    'q=json.load(sys.stdin)',
    'if "image" not in q: print(json.dumps(q))',
    'else:',
    '    m='+JSON.stringify({mime:'image/png',size:png.length,sha256:digest}),
    '    m.update({1:{"sha256":"../local.sqlite"},2:{"mime":"image/svg+xml"},3:{"size":1},4:{"mime":"image/jpeg"}}.get(q["image"],{}))',
    '    print(json.dumps(m))'
  ].join('\n'))
  const folder=join(cwd,'draft-media',digest.slice(0,2))
  await mkdir(folder,{recursive:true})
  const file=join(folder,digest)
  await writeFile(file,png)

  const probe=createServer().listen(0,'127.0.0.1')
  await once(probe,'listening')
  const port=probe.address().port
  await new Promise(resolve=>probe.close(resolve))
  const origin='http://127.0.0.1:'+port
  const env={...process.env,PORT:String(port),TEST_DB:isolated?'fixture.sqlite':''}
  server=spawn(process.execPath,['server.mjs',...(monitor?['--monitor-only']:[])],{cwd,env,windowsHide:true})
  await once(server.stdout,'data',{signal:AbortSignal.timeout(10000)})
  const post=(path,data,cookie='',source=origin)=>fetch(origin+path,{method:'POST',headers:{origin:source,cookie,
    'content-type':'application/json'},body:JSON.stringify(data)})
  const get=(path,cookie='')=>fetch(origin+path,{headers:{cookie}})
  const login=async(path,data)=>{
    const response=await post(path,data)
    assert.equal(response.status,200)
    return response.headers.get('set-cookie').split(';')[0]
  }
  return {file,post,get,login}
}

const ledger='/draft-ledger',image='/draft-ledger-image?id=90071992547409937&index='
const stores={view:'stores'},storeId='90071992547409937'
test('草稿上架明细仅管理员可读，保留长数字 ID，拒绝混合参数和篡改后的图片',async t=>{
  const {post,get,login,file}=await run(t)
  assert.equal((await get('/draft-ledger.css')).status,200)
  assert.equal((await get('/draft-ledger-view.mjs')).status,200)
  const admin=await login('/setup',credentials)
  const reader={...credentials,name:'reader'}
  assert.equal((await post('/user',reader,admin)).status,200)
  const user=await login('/login',reader)
  for(const cookie of ['',user]){
    for(const request of [stores,{storeId},{id:'1'}])assert.equal((await post(ledger,request,cookie)).status,403)
    assert.equal((await get(image+0,cookie)).status,403)
    assert.equal((await (await post('/state',{},cookie)).json()).draftLedger,undefined)
  }
  assert.equal((await (await post('/state',{},admin)).json()).draftLedger,true)
  assert.equal((await post(ledger,stores,admin,'https://invalid.example')).status,400)
  const query=async data=>(await post(ledger,data,admin)).json()
  assert.deepEqual(await query(stores),stores)
  for(const id of ['1',storeId,'9'.repeat(64)]){
    assert.deepEqual(await query({storeId:id}),{storeId:id,term:'',source:'',page:1})
  }
  assert.deepEqual(await query({storeId,term:' 甲店 ',source:'hub',page:2}),{storeId,term:'甲店',source:'hub',page:2})
  assert.deepEqual(await query({id:'90071992547409937'}),{id:'90071992547409937'})
  for(const status of ['pending','verified','missing']){
    assert.deepEqual(await query({storeId,status}),{storeId,term:'',source:'',page:1,status})
  }
  const badIds=['','0','01','-1','1.1','1\n',' 1','9'.repeat(65),null,1,{},['1']]
  for(const payload of [[],false,{},{term:'全店'},{source:'hub',page:1},{view:'all'},
    {...stores,storeId},{...stores,term:''},{...stores,page:1},{...stores,id:'1'},{...stores,status:'pending'},
    ...badIds.map(storeId=>({storeId})),{id:'1',storeId},{storeId,unknown:1},
    {id:1},{id:'-1'},{id:'0'},{id:'1',page:1},{id:'18446744073709551616'},{id:'1',image:0},
    {storeId,page:1.1},{storeId,page:-1},{storeId,source:'fake'},{storeId,status:'invalid'},
    {storeId,term:'x'.repeat(301)},{storeId,term:'\0'}]){
    assert.equal((await post(ledger,payload,admin)).status,400,JSON.stringify(payload))
  }
  for(const index of [1,2,3,4,201,'','0.1','-1','0&index=1','0&path=local.sqlite']){
    assert.equal((await get(image+index,admin)).status,400,String(index))
  }
  const response=await get(image+0,admin)
  assert.equal(response.headers.get('content-type'),'image/png')
  assert.equal(response.headers.get('x-content-type-options'),'nosniff')
  assert.equal(response.headers.get('cache-control'),'no-store')
  assert.deepEqual(Buffer.from(await response.arrayBuffer()),png)
  const altered=Buffer.from(png)
  altered[12]^=1
  await writeFile(file,altered)
  assert.equal((await get(image+0,admin)).status,400)
})

test('监控专用服务不开放上架明细',async t=>{
  const {post,get}=await run(t,{monitor:true})
  for(const request of [stores,{storeId}])assert.equal((await post(ledger,request)).status,404)
  assert.equal((await get(image+0)).status,404)
})

test('TEST_DB 保留页面入口但禁用生产查询',async t=>{
  const {post,get,login}=await run(t,{isolated:true})
  const admin=await login('/setup',credentials)
  assert.equal((await (await post('/state',{},admin)).json()).draftLedger,true)
  for(const request of [stores,{storeId}])assert.equal((await post(ledger,request,admin)).status,400)
  assert.equal((await get(image+0,admin)).status,400)
})
