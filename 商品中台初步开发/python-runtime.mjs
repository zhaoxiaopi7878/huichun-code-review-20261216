import {execFile} from 'node:child_process'
import {join} from 'node:path'
import {promisify} from 'node:util'

export const project=process.env.TEMU_UPLOAD||'E:/ai工作区/temu-upload'
export const interpreter=join(project,'.venv/Scripts/python.exe')
const run=promisify(execFile)

// Only report known failure types. stderr can contain local paths or shop data.
export function runtimeError(code){
  if(code===103||code==='ENOENT')return '中台主机找不到 Python 解释器，请检查 temu-upload 虚拟环境及其基础路径。'
  if(code==='EACCES'||code==='EPERM')return '中台主机无权运行 Python，请检查本机程序权限。'
  return ''
}

// Exercise the same interpreter used by the workers, without touching accounts or network shares.
export async function checkRuntime(){
  try{
    await run(interpreter,['-B','-X','utf8','-c',
      'import ssl, sqlite3, openpyxl, playwright.sync_api; from PIL import Image, _imaging'],
      {timeout:15000,windowsHide:true})
  }catch(err){
    throw Error(runtimeError(err.code)||'中台 Python 依赖检查失败，请检查 temu-upload 虚拟环境中的依赖包。')
  }
}
