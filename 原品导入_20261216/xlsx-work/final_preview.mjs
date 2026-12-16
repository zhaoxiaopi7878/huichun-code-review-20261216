import {FileBlob,SpreadsheetFile} from '@oai/artifact-tool'
import fs from 'node:fs/promises'
const w=await SpreadsheetFile.importXlsx(await FileBlob.load('integrated.xlsx'))
for (let [i,s] of ['A1:F6','A1:E7','A1:C6'].entries()){
 const p=await w.render({sheetName:w.worksheets.getItemAt(i+4).name,range:s,scale:i===1?0.74:1,format:'png'})
 await fs.writeFile("helper"+i+".png",new Uint8Array(await p.arrayBuffer()))
}
