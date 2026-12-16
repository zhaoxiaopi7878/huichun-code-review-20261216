// Both the page and the server must discard inapplicable dependent fields.
export const isBrand=name=>name==='品牌'||name==='品牌名'
export const textProperty=p=>p.control===0&&p.free&&!p.values.length&&p.max===1&&!isBrand(p.name)
export const propertyLimit=p=>textProperty(p)&&Number(p.maxValue)>0?Math.min(32767,Number(p.maxValue)):250

// 四次 Temu 商品提交记录及上架入参表共同使用的协议。历史回执独立只读。
export const agreement=Object.freeze({
  '合规协议版本':'V2.0',
  '合规协议URL':'https://dl.kwcdn.com/seller-public-file-us-tag/2079f603b6/56888d17d8166a6700c9f3e82972e813.html'
})
export const sensitivityFlag='是否敏感(0/1)'
// 与 product_center.敏感属性填写字典使用相同的名称、单位和精度。
export const sensitiveTypes=[
  {name:'纯电',code:110001,fields:[['储电容量(Wh)',200,3]]},
  {name:'内电',code:120001,fields:[['储电容量(Wh)',100,3]]},
  {name:'磁性',code:130001},
  {name:'液体',code:140001,fields:[['液体容量(mL)',1000,1]]},
  {name:'粉末',code:150001},
  {name:'膏体',code:160001},
  {name:'刀具',code:170001,fields:[['刀具长度(cm)',110,1],['刀尖角度(度)',360,0,true]]}
]
export const limitNames=[...new Set(sensitiveTypes.flatMap(t=>t.fields?.map(f=>f[0])||[]))]
export function sensitivityNames(fields){
  const text=String(fields['敏感属性']||fields['敏感类型码']||'').trim()
  return [...new Set(text.split(/[,，、;；\s]+/).filter(Boolean).map(v=>sensitiveTypes.find(t=>String(t.code)===v)?.name||v))]
}
export function sensitiveLimits(names,angleExempt=false){
  const rules=new Map()
  for(const type of sensitiveTypes){
    if(!names.includes(type.name))continue
    for(const [field,max,precision,conditional] of type.fields||[]){
      if(conditional&&angleExempt)continue
      if(!rules.has(field)||rules.get(field).max>max)rules.set(field,{max,precision,conditional})
    }
  }
  return rules
}
export function logisticsError(fields,angleExempt=false){
  if(fields[sensitivityFlag]!=='1')return null
  const names=sensitivityNames(fields)
  if(!names.length||names.some(n=>!sensitiveTypes.some(t=>t.name===n)))return ['敏感属性','请选择敏感属性']
  for(const [field,{max,precision}] of sensitiveLimits(names,angleExempt)){
    const value=fields[field]||''
    if(!value)return [field,'请填写'+field]
    if(!/^\d+(\.\d+)?$/.test(value)||Number(value)<=0||Number(value)>max)return [field,field+' 须大于 0 且不超过 '+max]
    if((value.split('.')[1]||'').replace(/0+$/,'').length>precision)return [field,field+(precision?' 最多保留 '+precision+' 位小数':' 须填写整数')]
  }
  return null
}
export function normalizeLogistics(fields,angleExempt=false){
  const names=fields[sensitivityFlag]==='1'?sensitivityNames(fields):[]
  const limits=sensitiveLimits(names,angleExempt)
  for(const field of limitNames)if(!limits.has(field))delete fields[field]
  if(names.length)fields['敏感属性']=names.join('、')
  else delete fields['敏感属性']
  delete fields['敏感类型码']
}

// Use the same field names and units as the upload workbook.
export const detailSections=[
  ['基本信息','商品标题','品牌','SKU编码','库存'],
  ['包装尺寸与重量','长(mm)','宽(mm)','高(mm)','毛重(g)','净重(g)'],
  ['价格与规格','SKU价格(元)','供应商价格(元)','建议售价(USD)','币种'],
  ['产地与数量','产地国家','产地地区ID','净含量数值(g)','净含量单位码','件数','件数单位码'],
  ['商品描述','商品描述']
]
export const detailNames=[...detailSections.flatMap(([, ...names])=>names),sensitivityFlag,'敏感属性',...limitNames,...Object.keys(agreement)]
// 与原来的两组字段同名同格式。只识别正整数编号的规格名称、规格值。
export function specNumber(name){
  const index=Number(/^规格([1-9]\d*)(?:名称|值)$/.exec(name)?.[1])
  return Number.isSafeInteger(index)?index:0
}
// 只限制自定义规格组；每组的可选值数量由另一个字段 singleSpecValueNum 表示。
export function specLimit(template){
  const limit=template?.inputMaxSpecNum
  return Number.isSafeInteger(limit)&&limit>=0?limit:null
}
export function specLimitError(fields,template){
  const limit=specLimit(template)
  if(limit===null)return ''
  const excess=Object.keys(fields).some(name=>specNumber(name)>limit&&String(fields[name]??'').trim())
  if(!excess)return ''
  return limit===0?'当前类目不支持自定义规格，请移除已填规格后保存。':
    '当前类目最多允许 '+limit+' 组自定义规格，请移除超出的规格后保存。'
}
export const sizeNames=['长(mm)','宽(mm)','高(mm)']
export function fieldType(name){
  if(sizeNames.includes(name))return 'size'
  if(['库存','件数'].includes(name))return 'integer'
  if(['供应商价格(元)','SKU价格(元)','建议售价(USD)'].includes(name))return 'price'
  if(/\((g|mL|Wh|cm|度)\)$/.test(name))return 'decimal'
  return 'text'
}
export function detailError(name,value){
  if(typeof value!=='string'||value.length>32767)return '请检查'+name
  if(!value)return ''
  if(name==='品牌'&&(value.length>250||/[\x00-\x1f\x7f\u2028\u2029]/.test(value)))return '品牌名称最多 250 个字符，请使用单行文字'
  const type=fieldType(name)
  if(type==='size'&&!/^[1-9]\d{0,8}$/.test(value))return name+' 请填写正整数'
  if(type==='integer'&&!/^\d{1,12}$/.test(value))return name+' 请填写非负整数'
  if(type==='price'&&!/^\d{1,10}(\.\d{1,2})?$/.test(value))return name+' 请填写非负金额，最多两位小数'
  if(type==='decimal'&&!/^\d{1,12}(\.\d{1,12})?$/.test(value))return name+' 请填写非负数字'
  if(name==='是否敏感(0/1)'&&!['0','1'].includes(value))return '请选择是否敏感'
  return ''
}
export function volumeCm3(fields){
  const sizes=sizeNames.map(name=>fields[name])
  if(!sizes.every(v=>/^[1-9]\d{0,8}$/.test(v)))return ''
  const mm3=sizes.reduce((product,v)=>product*BigInt(v),1n)
  return (mm3/1000n).toString()+('.'+(mm3%1000n).toString().padStart(3,'0')).replace(/\.?0+$/,'')
}

const brandLine=/^([ \t]*品牌名?[ \t]*[=＝])[ \t]*(.*)$/m
export const brandValue=text=>brandLine.exec(text||'')?.[2].trim()||''
export function withBrand(text,brand,replace=false){
  if(!brand)return replace?text.split(/\r?\n/).filter(line=>!brandLine.test(line)).join('\n'):text
  if(brandLine.test(text)){
    if(!replace&&brandValue(text))return text
    return text.replace(brandLine,(_,prefix)=>prefix+brand)
  }
  return [text,'品牌='+brand].filter(Boolean).join('\n')
}

export function brandChoice(prop,answers,brand){
  if(!brand)return null
  const option=options(prop,answers).find(v=>v.label.toLowerCase()===brand.toLowerCase())
  return option?{id:option.id,label:option.label}:prop.free?{id:'',label:brand}:null
}

// Resolve stored labels against this category, without inventing option IDs.
export function fromText(props,text){
  const answers={}
  for(const line of text.split(/\r?\n/)){
    const i=line.search(/[=＝]/)
    if(i<1)continue
    const name=line.slice(0,i).trim(), label=line.slice(i+1).trim()
    const p=props.find(p=>p.name===name)||(isBrand(name)&&props.find(p=>isBrand(p.name)))
    if(!p||!label||label.length>propertyLimit(p))continue
    const exact=p.values.filter(v=>v.label===label||(isBrand(name)&&v.label.toLowerCase()===label.toLowerCase()))
    if(exact.length>1||(!exact.length&&!p.free))continue
    const choice=exact[0]||{id:'',label}
    const selected=answers[p.key]??=[]
    if(selected.length<p.max&&!selected.some(v=>v.label===choice.label))selected.push({id:choice.id,label:choice.label})
  }
  return edited(props,answers)
}

// Template keys and option IDs can change between historical and live templates.
// Keep exact choices first, then match by property name and displayed value.
export function remapAnswers(props,current,previous,storedText){
  let text=storedText||''
  if(previous)text=previous.flatMap(p=>(current[p.key]||[]).map(v=>p.name+'='+v.label)).join('\n')
  const restored=fromText(props,text)
  const mapped={}
  for(const p of props){
    const values=current[p.key]||[]
    const matching=values.map(v=>p.values.find(o=>o.id===v.id&&o.label===v.label)||p.values.find(o=>o.label===v.label)||v)
    mapped[p.key]=(restored[p.key]?.length>matching.length?restored[p.key]:matching).slice(0,p.max)
  }
  return edited(props,mapped)
}

export function options(p,answers){
  if(!p.parent)return p.values
  const parentIds=(answers[p.parent]||[]).map(a=>a.id)
  if(!parentIds.length)return []
  return p.values.filter(v=>!v.parents?.length || v.parents.some(id=>parentIds.includes(String(id))))
}

export function active(props,answers){
  const visible=new Set()
  for(let pass=0;pass<props.length;pass++){
    const n=visible.size
    for(const p of props){
      if(!p.parent || (visible.has(p.parent)&&answers[p.parent]?.length&&(!p.values.length||options(p,answers).length)))visible.add(p.key)
    }
    if(visible.size===n)break
  }
  return props.filter(p=>visible.has(p.key))
}

export function edited(props,answers){
  let next={...answers}
  for(let pass=0;pass<props.length;pass++){
    const clean={}
    for(const p of active(props,next)){
      const valid=options(p,next)
      const values=(next[p.key]||[]).filter(a=>valid.some(v=>v.id===a.id&&v.label===a.label)||(p.free&&!a.id))
      if(values.length)clean[p.key]=values
    }
    if(JSON.stringify(clean)===JSON.stringify(next))break
    next=clean
  }
  return next
}
