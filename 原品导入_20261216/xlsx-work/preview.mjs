import {FileBlob,SpreadsheetFile} from '@oai/artifact-tool'
import fs from 'node:fs/promises'
const w=await SpreadsheetFile.importXlsx(await FileBlob.load('D:/下载/原品属性表_WPS修复版.xlsx'))
console.log((await w.inspect({kind:'sheet',include:'id,name',maxChars:700})).ndjson)
for (let [i,s] of ['A1:I5','A1:H5','A1:E8','A1:C6'].entries()){
 const p=await w.render({sheetName:w.worksheets.getItemAt(i).name,range:s,scale:0.85,format:'png'})
 await fs.writeFile("orig"+i+".png",new Uint8Array(await p.arrayBuffer()))
}
