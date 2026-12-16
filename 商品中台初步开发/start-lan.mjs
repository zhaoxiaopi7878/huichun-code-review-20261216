import {readFileSync} from 'node:fs'
import {join} from 'node:path'
import https from 'node:https'
import {once} from 'node:events'
import {createServer} from 'node:net'

const address='192.0.2.10', port=18710
async function available(host,port){
  const test=createServer()
  try{
    test.listen({host,port,exclusive:true})
    await once(test,'listening')
    await new Promise(resolve=>test.close(resolve))
    return true
  }catch(err){
    if(err.code==='EADDRINUSE')return false
    throw err
  }
}
async function main(){
  const lanFree=await available(address,port)
  if(!lanFree){
    const ca=readFileSync(join(process.env.LOCALAPPDATA,'Huichun','LAN','lan.crt'))
    await new Promise((resolve,reject)=>{
      const req=https.get({host:address,port,path:'/',ca,timeout:3000},res=>{
        res.resume()
        if(![200,502].includes(res.statusCode))reject(new Error('Port 18710 in use'))
        else resolve()
      })
      req.on('timeout',()=>req.destroy())
      req.on('error',()=>reject(new Error('Port 18710 in use. No processes changed.')))
    })
  }
  if(await available('127.0.0.1',8710)){
    process.env.PORT='8710'
    delete process.env.TEST_DB
    await import('./server.mjs')
  }else{
    const local=await fetch('http://127.0.0.1:8710/app.js',{signal:AbortSignal.timeout(3000),redirect:'error'})
    if(!local.ok||await local.text()!==readFileSync(new URL('./app.js',import.meta.url),'utf8'))
      throw new Error('Port 8710 in use. No processes changed.')
  }
  if(lanFree)await import('./lan.mjs')
  else console.log('Running at https://'+address+':'+port)
}
main().catch(e=>{console.error(e.message);process.exitCode=1})
