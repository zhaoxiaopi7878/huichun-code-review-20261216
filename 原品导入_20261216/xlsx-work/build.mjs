import {SpreadsheetFile,Workbook} from '@oai/artifact-tool';
import fs from 'node:fs/promises';
const rows=JSON.parse(await fs.readFile('data.json','utf8'))
const w=Workbook.create({defaultFont:'Helvetica Neue'})
const list=['原品基础信息','原品属性明细','原品敏感属性','原品类目关联']
const [base,attrs,sens,cats]=list.map(n=>w.worksheets.add(n))
const font='Helvetica Neue',ink='#182E43',blue='#1F5076',gold='#FFF3D3',mist='#EAF3FA',red={fill:'#FFE6DE',font:{bold:true,color:'#993814'}}
const abc='ABCDEFGHIJKLMNOPQRSTUVWXYZ'
const range=(s,a)=>s.getRange(a)
const write=(s,a,v)=>s.getRange(a).values=[[v]]
const stylize=(s,area,fill,align='left')=>{const r=s.getRange(area);r.format.fill=fill;r.format.horizontalAlignment=align}
const config=[
 [base,'原品档案','每个编码只填一行。属性条数自动统计，净含量与净重分别填写。','OriginalProducts',
  ['原品编码','原品名称','属性条数','毛重 (g)','净重 (g)','长 (mm)','宽 (mm)','高 (mm)','净含量数值','净含量单位','包装形状','包装类型','启用状态','备注','原表核对提示'],
  [26,56,14,14,14,14,14,14,16,16,18,18,15,33,43],
  rows.map(r=>[r.code,r.name,null,...r.nums,null,null,null,null,null,null,r.review])],
 [attrs,'商品属性与选项','每个属性值占一行。多选时重复原品编码和属性名，分别填写各个值。','OriginalAttributes',
  ['原品编码','原品名称','属性名称','属性值'],[26,56,31,41],
  rows.flatMap(r=>r.attrs.map(([k,v])=>[r.code,null,k,v]))],
 [sens,'物流敏感信息','多种敏感属性分行填写。明确为非敏感时选“普货”，情况未知时留空。','OriginalLogistics',
  ['原品编码','原品名称','敏感属性','补充字段','数值','单位','备注'],[26,56,17,24,13,13,32],
  rows.map(r=>[r.code,null,r.sens,null,null,null,null])],
 [cats,'场景和平台类目','按原品和场景分行填写。末级类目 ID 以平台为准，同一原品最多指定一个默认类目。','OriginalCategories',
  ['原品编码','原品名称','场景ID','末级类目ID','类目路径','是否默认'],[26,56,18,20,68,16],
  rows.map(r=>[r.code,null,null,null,null,null])]]
w.names.addRange('OriginalCodeList',"'原品基础信息'!$B$6:$B$261")
const drop=(sheet,address,ch)=>sheet.getRange(address).dataValidation={rule:{type:'list',...(Array.isArray(ch)?{values:ch}:{formula1:ch})}}
const pos=(s,a,int=false)=>s.dataValidations.add({range:a,rule:{type:int?'whole':'decimal',operator:'greaterThan',formula1:0}})
for(const [s,title,note,tableName,head,widths,data] of config){
 const last=5+data.length,end=abc[head.length],block=s.getRange('B2:'+end+last);
 s.showGridLines=false;s.tabColor=s===base?'#194B70':'#317895'
 block.format.font={name:font,size:10,color:ink}
 block.format.verticalAlignment='center'
 widths.forEach((v,i)=>s.getCell(1,i+1).format.columnWidth=v)
 range(s,'A1:A5').format.columnWidth=2.83203125
 write(s,'B2',title);write(s,'B3',s.name);write(s,'C3',note)
 range(s,'B2').format.font={name:font,size:14,bold:true,color:blue}
 range(s,'B2:'+end+'2').format.borders={bottom:{style:'thin',color:'#9DBECD'}}
 range(s,'B2').format.rowHeight=25; range(s,'B3').format.rowHeight=20;range(s,'B4').format.rowHeight=6;
 range(s,'B3').format.font={name:font,size:10,color:'#1D6980',bold:true}
 range(s,'C3').format.font={name:font,size:10,color:'#405D72'}
 range(s,'B5:'+end+'5').values=[head]
 range(s,'B6:'+end+last).values=data
 range(s,'B5:'+end+last).format.rowHeight=14
 const table=s.tables.add('B5:'+end+last,true,tableName)
 table.style='TableStyleLight1';table.showFilterButton=true
 const heading=range(s,'B5:'+end+'5')
 heading.format.fill='#205479';heading.format.font={name:font,bold:true,size:10,color:'#FFFFFF'}
 heading.format.horizontalAlignment='center';heading.format.borders={insideVertical:{style:'thin',color:'#FFFFFF'}}
 range(s,'B6:B'+last).setNumberFormat('@')
 range(s,'B6:B'+last).format.font={name:font,size:10,color:'#17496E',bold:true}
 if(s===base){
   range(s,'E6:I'+last).format.horizontalAlignment='right'
   range(s,'G6:I'+last).setNumberFormat('0')
   stylize(s,'D6:D'+last,mist,'right');stylize(s,'J6:O'+last,gold)
   range(s,'J6:J'+last).format.horizontalAlignment='right'
   range(s,'P6:P'+last).format.font={name:font,size:10,color:'#905322'}
   range(s,'D6:D'+last).setNumberFormat('#,##0')
   drop(s,'K6:K2005',['g','kg','mg','mL','L','片','张','个','支','抽','粒','包'])
   drop(s,'N6:N2005',['启用','停用'])
   pos(s,'E6:F2005');pos(s,'G6:I2005',true);pos(s,'J6:J2005')
   range(s,'B6:B2005').conditionalFormats.addCustom('=AND(B6<>"",COUNTIF($B$6:$B$2005,B6)>1)',red)
   range(s,'E6:F2005').conditionalFormats.addCustom('=AND($E6<>"",$F6<>"",$F6>$E6)',red)
   range(s,'D6:D'+last).conditionalFormats.addCustom('=AND($B6<>"",D6=0)',{font:{color:'#985312'},fill:'#FFF1D2'})
 }else{
   stylize(s,'C6:C'+last,mist)
   drop(s,'B6:B'+(s===attrs?15005:2005),'OriginalCodeList')
   if(s===attrs){
    range(s,'D6:E'+last).setNumberFormat('@')
    drop(s,'D6:D15005','AttributeKeys')
    drop(s,'E6:E15005','INDEX(AttributeValues,0,MATCH($D6,AttributeKeys,0))')
   }
   if(s===sens){
     stylize(s,'E6:H'+last,gold)
     range(s,'F6:F'+last).format.horizontalAlignment='right'
     range(s,'D6:D'+last).conditionalFormats.addCustom('=AND($B6<>"",D6="")',{fill:gold})
     drop(s,'D6:D2005',['普货','液体','膏体','粉末','纯电','内电','磁性','刀具'])
     pos(s,'F6:F2005')
   }
   if(s===cats){
    stylize(s,'D6:G'+last,gold)
    range(s,'D6:E'+last).setNumberFormat('@')
    drop(s,'G6:G2005',['是','否'])
    drop(s,'F6:F2005','PathList')
    range(s,'G6:G2005').conditionalFormats.addCustom('=AND($G6="是",COUNTIFS($B$6:$B$2005,$B6,$G$6:$G$2005,"是")>1)',red)
   }
 }
 s.freezePanes.freezeRows(5);s.freezePanes.freezeColumns(s===base?3:2)
 console.log(s.name,last)
}
for(const s of [attrs,sens,cats]){
 const last=s===attrs?6939:261
 range(s,'C6:C'+last).formulas=Array.from({length:last-5},(_,i)=>['=IF(B'+(i+6)+'="","",IFERROR(VLOOKUP(B'+(i+6)+',\'原品基础信息\'!$B$6:$C$2005,2,FALSE),"编码待核对"))'])
}
range(base,'D6:D261').formulas=rows.map((_,i)=>['=COUNTIF(\'原品属性明细\'!$B$6:$B$15005,B'+(i+6)+')'])
console.log('recalc')
w.recalculate()
console.log('results',range(attrs,'C6').values,range(base,'D6').values)
console.log((await w.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!',options:{useRegex:true,maxResults:3},maxChars:450})).ndjson)
await(await SpreadsheetFile.exportXlsx(w)).save('structured.xlsx')
for(const [i,r] of ['A1:P13','A1:E13','A1:H13','A1:G13'].entries()){
 const blob=await w.render({sheetName:list[i],range:r,scale:i===0?0.85:1,format:'png'})
 await fs.writeFile('new'+i+'.png',new Uint8Array(await blob.arrayBuffer()))
}
