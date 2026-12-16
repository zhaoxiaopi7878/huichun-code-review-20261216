import https from 'node:https'
import http from 'node:http'
import {readFileSync} from 'node:fs'
import {join} from 'node:path'
import {BlockList} from 'node:net'

const ip='192.0.2.10', port=18710
const local='127.0.0.1:8710', host=ip+':'+port
const source=new BlockList()
source.addSubnet('192.0.2.0',24,'ipv4')
const certDir=join(process.env.LOCALAPPDATA,'Huichun','LAN')
const allowed=new Set(['/','/index.html','/style.css','/app.js','/editor.css','/editor.mjs','/property-rules.mjs','/template','/original','/thumb','/image',
  '/assets/logo.svg','/assets/icons.svg','/assets/studio.svg','/assets/folder.svg','/assets/excel.svg'])
const posts=new Set(['/login','/logout','/state','/catalog','/draft','/preview','/library','/finish','/discard','/edit','/detail','/delete','/assign','/user'])
allowed.add('/store-health-view.mjs')
posts.add('/store-health')
allowed.add('/product-monitor-view.mjs')
allowed.add('/product-monitor.css')
posts.add('/product-monitor')
allowed.add('/store-drafts-view.mjs')
posts.add('/store-drafts')
allowed.add('/groups-view.mjs')
posts.add('/image-groups')
posts.add('/listed')
allowed.add('/draft-ledger-view.mjs')
allowed.add('/draft-ledger.css')
allowed.add('/draft-ledger-image')
posts.add('/draft-ledger')
const attempts=new Map()
setInterval(()=>attempts.clear(),60000).unref()

const upstream=await fetch('http://'+local+'/state',{method:'POST',headers:{Origin:'http://'+local,'Content-Type':'application/json'},body:'{}'})
if(!upstream.ok||!(await upstream.json()).ready) throw Error('请先启动本机中台并完成管理员设置')
const server=https.createServer({
  key:readFileSync(join(certDir,'lan.key')),cert:readFileSync(join(certDir,'lan.crt')),
  minVersion:'TLSv1.2',requestTimeout:600000
},(req,res)=>{
  function fail(status){
    if(!res.headersSent)res.writeHead(status,{'Cache-Control':'no-store','Content-Type':'text/plain;charset=utf-8'})
    res.end(status===502?'本机中台暂时不可用':status===429?'登录请求过多，请稍后再试':'请求未获许可')
  }
  const remote=req.socket.remoteAddress
  if(!source.check(remote,'ipv4')||req.headers.host!==host)return fail(403)
  const path=req.url.split('?')[0]
  const post=req.method==='POST'
  if(post){
    if(req.headers.origin!=='https://'+host||!posts.has(path))return fail(403)
    if(path==='/login'){
      const n=1+(attempts.get(remote)||0)
      attempts.set(remote,n)
      if(n>15)return fail(429)
    }
  }else if(req.method!=='GET'||!allowed.has(path))return fail(404)
  const headers={host:local}
  if((path==='/product-monitor'||path==='/store-drafts')&&req.headers.accept==='application/x-ndjson')headers.accept=req.headers.accept
  if(post)headers.origin='http://'+local
  const sid=req.headers.cookie?.match(/(?:^|; *)__Host-huichun=([a-f0-9]{48})(?:;|$)/)?.[1]
  if(sid)headers.cookie='hub='+sid
  for(const k of ['content-type','content-length'])if(req.headers[k])headers[k]=req.headers[k]
  const upstream=http.request({host:'127.0.0.1',port:8710,method:req.method,path:req.url,headers},response=>{
    const out={...response.headers}
    for(const k of ['connection','keep-alive','transfer-encoding'])delete out[k]
    if(out['set-cookie'])out['set-cookie']=out['set-cookie'].map(c=>c.replace(/^hub=/,'__Host-huichun=')+'; Secure')
    out['referrer-policy']='same-origin'
    res.writeHead(response.statusCode,out)
    response.on('error',()=>res.destroy())
    response.pipe(res)
  })
  upstream.on('error',()=>fail(502))
  res.on('close',()=>upstream.destroy())
  req.on('error',()=>upstream.destroy())
  req.pipe(upstream)
})
server.on('error',err=>{
  console.error(err.code==='EADDRINUSE'?'18710 已占用，未更改其他服务':err.message)
  process.exitCode=1
})
server.listen({host:ip,port,exclusive:true},()=>console.log('汇纯商品中台 https://'+host))
