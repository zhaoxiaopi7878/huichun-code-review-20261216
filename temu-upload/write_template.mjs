import fs from "node:fs/promises";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname } from "node:path";
import { pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const library = require.resolve("@oai/artifact-tool", {paths:[dirname(process.execPath),dirname(process.argv[1])]});
const {FileBlob, SpreadsheetFile, Workbook} = await import(pathToFileURL(library).href);
const [source, base, output] = process.argv.slice(2);
const sheets = JSON.parse(await fs.readFile(source, "utf8"));
const wb = existsSync(base) ? await SpreadsheetFile.importXlsx(await FileBlob.load(base)) : Workbook.create();
if (!wb.worksheets.items.some(s => s.name === "历史创建核对")) {
  sheets["历史创建核对"] = [
    ["来源商品ID","新商品ID","提交标题","规格","供货价(CNY)","已核对的流程差异"],
    ["88000000000000999","490000002","清洁膏示例","40g",35,"复用平台图片地址；8张轮播图、3张外包装图。"],
    ...["M","L","XL"].map(size => ["490000003","490000004","黑色多尺码示例","Black / "+size,10,"同一款式下每个尺码一行；补齐新版件数与单位，省略了图文详情。"])
  ];
}

const widths = new Map(Object.entries({
  "类目路径":74,"商品标题":74,"示例标题":74,"说明":100,"来源数据JSON":106,"JSON路径":106,"转上架任务时需核对":72,
  "类目名称":32,"商品标识":16,"来源字段":48,"字段":36,"英文商品名":58,"字段说明":40,"模板位置或用途":38,
  "采集文件路径":58,"平台图片URL":68,"SKU图文件名":68,"文件名":68,"SHA256":68,"属性名":34,"属性值":44,
  "库内值举例":46,"规格原文":35,"受限站点":40,"受限PG站点":40,"观察到的类型":22
}));
let n=0;
for (const [name, matrix] of Object.entries(sheets)) {
  const sheet = wb.worksheets.items.find(s=>s.name === name) ?? wb.worksheets.add(name);
  for (const t of [...sheet.tables.items]) t.delete();
  sheet.getUsedRange()?.clear({applyTo:"all"});
  const headers=matrix[0], columns=headers.length;
  const body=sheet.getRangeByIndexes(0,0,matrix.length,columns);
  for (let i=0; i<matrix.length; i+=300) {
    const batch=matrix.slice(i,i+300);
    if (batch.some(row=>row.length!==columns)) throw new Error("表头与数据列数不符 "+name);
    sheet.getRangeByIndexes(i,0,batch.length,columns).values=batch;
  }
  const table=sheet.tables.add(body.address.split("!").at(-1),true,"CategoryData"+(++n));
  table.style="TableStyleLight9";
  table.showBandedRows=false;
  body.format.font={name:"微软雅黑",size:10};
  body.format.verticalAlignment="center";
  body.format.rowHeight=20;
  body.format.wrapText=false;
  headers.forEach((h,i)=>{
    const col=sheet.getRangeByIndexes(0,i,matrix.length,1);
    col.format.columnWidth=widths.get(h) ?? Math.max(16,/ID|编码/.test(h)?22:0,Math.min(36,h.length*2+5));
    if (/ID|条码|编码|SHA256/.test(h)) col.setNumberFormat("@");
  });
  if (["类目索引","商品主表","字段说明"].includes(name)) {
    body.format.wrapText=true;
    body.format.rowHeight=52;
  }
  const header=sheet.getRangeByIndexes(0,0,1,columns);
  header.format.fill="#2F5597";
  header.format.font={name:"微软雅黑",bold:true,size:10,color:"#FFFFFF"};
  header.format.rowHeight=31;
  header.format.horizontalAlignment="center";
  header.format.wrapText=true;
  sheet.freezePanes.freezeRows(1);
  if (name==="图片") {
    const range=sheet.getRange("B2:B"+Math.max(matrix.length+200,1000));
    range.dataValidation.clear();
    range.dataValidation={rule:{type:"list",values:["主图","轮播图","外包装图","详情图","款式预览图","SKU图","颜色图"]}};
  }
}
wb.worksheets.setActiveWorksheet("类目索引");
const file=await SpreadsheetFile.exportXlsx(wb);
await file.save(output);
if (process.env.TEMU_TEMPLATE_PREVIEW) {
  const preview=await wb.render({sheetName:"类目索引",range:"A1:F5",scale:0.85,format:"png"});
  await fs.writeFile(process.env.TEMU_TEMPLATE_PREVIEW,new Uint8Array(await preview.arrayBuffer()));
}
