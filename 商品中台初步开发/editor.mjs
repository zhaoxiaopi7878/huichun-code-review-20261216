import {active,options,edited,fromText,remapAnswers,isBrand,brandValue,brandChoice,detailSections,specNumber,specLimit,specLimitError,detailError,fieldType,volumeCm3,
  agreement,sensitivityFlag,sensitiveTypes,sensitivityNames,sensitiveLimits,limitNames,logisticsError,textProperty,propertyLimit} from './property-rules.mjs'

export function openEditor({root,api,icon,esc,existing,recent,commit,done,cancel,readOnly=false}){
  const ctx={dirty:false,saving:false}
  const $=s=>root.querySelector(s)
  const all=s=>[...root.querySelectorAll(s)]
  const button=(key,text,cls='',glyph='',extra='')=>'<button type="button" class="'+cls+'" data-op="'+key+'" '+extra+'>'+(glyph?icon(glyph,16):'')+text+'</button>'
  const pathText=path=>path.map(n=>esc(n)).join(icon('chevron-right',14))
  const samePath=(a,b)=>a.length===b.length&&a.every((v,i)=>v===b[i])
  const starts=(a,b)=>b.every((v,i)=>v===a[i])
  const index=new Map()
  let nodes=[],selected=[],category=null,template=null,answers={},live=false,busy=false
  let chain=[],focusKey=null,fromExisting=true
  const touchedProps=new Set()
  const stored={'商品标题':existing?.title,'SKU编码':existing?.sku,'SKU价格(元)':existing?.price,'商品描述':existing?.desc,...existing?.fields}
  const savedSpecNames=Object.keys(stored).filter(name=>specNumber(name)&&String(stored[name]??'').trim())
  if(!readOnly)Object.assign(stored,agreement)
  let angleExempt=false,checkedCategory=null
  stored['品牌']=brandValue(stored['类目属性'])||existing?.brand||stored['品牌']||''
  const inputValues=()=>Object.fromEntries(all('[data-detail]').map(el=>[el.name,el.value.trim()]))
  const message=text=>$('#saveError').textContent=text
  function detailInput(name,initial=stored[name]){
    const type=fieldType(name),value=String(initial??'')
    const mode=type==='text'?'text':type==='size'||type==='integer'?'numeric':'decimal'
    const unit=name.match(/\((mm|g|元|USD|mL|Wh|cm|度)\)$/)?.[1]
    const brand=name==='品牌'
    const label=name==='商品描述'?'':name.split('(')[0],full=['商品标题','品牌','商品描述'].includes(name)
    const locked=Object.hasOwn(agreement,name)
    const attrs=' name="'+name+'" data-detail aria-label="'+name+'" '+(readOnly||locked?'readonly ':'')
    const control=name==='商品描述'?'<textarea rows="3" maxlength="32767"'+attrs+'>'+esc(value)+'</textarea>':
      '<input'+attrs+(brand&&!readOnly?' list="brandOptions"':'')+' inputmode="'+mode+'" maxlength="'+(brand?250:32767)+'" value="'+esc(value)+'" autocomplete="off" placeholder="'+(readOnly?'—':brand?'请输入品牌名称':name==='商品标题'?'填写商品标题':'')+'">'
    return '<label class="detailField '+(full?'spanAll':type==='size'?'sizeField':'')+'">'+(brand?'<strong id="brandRequired" hidden>*</strong>':'')+label+
      '<span>'+control+(unit?'<small>'+unit+'</small>':'')+'</span></label>'
  }
  function detailSection([heading,...names]){
    let action='',extra=''
    if(names.includes('长(mm)'))action='<span class="volumeLine">体积 <b id="volume" aria-live="polite"></b></span>'
    if(heading==='价格与规格'){
      if(!readOnly)action='<div class="specActions"><small id="specLimit"></small>'+
        button('addSpec','新增规格','link','plus','aria-describedby="specLimit"')+'</div>'
      extra='<div id="specRows"></div>'+(readOnly?'':'<small class="specNote" role="status"></small>')
    }
    return '<section><div class="sectionHead"><h2>'+heading+'</h2>'+action+'</div>'+
      '<div class="detailGrid">'+names.map(name=>detailInput(name)).join('')+'</div>'+extra+'</section>'
  }
  const specValues=()=>all('.specRow').map(row=>[...row.querySelectorAll('input')].map(el=>el.value))
  const filledSpec=pair=>pair.some(value=>value.trim())
  function renderSpecs(rows=specValues()){
    const limit=specLimit(template)
    const minimum=Math.min(2,limit??2)
    // 切换或更新类目时只收起空白行。超限时保留全部已填规格，供用户选择移除哪一组。
    if(limit!==null&&rows.length>limit)rows=rows.filter(filledSpec)
    while(rows.length<minimum)rows.push(['',''])
    const overflow=limit!==null&&rows.length>limit
    $('#specRows').innerHTML=rows.map(([name,value],i)=>{
      const prefix='规格'+(i+1)
      const remove=readOnly||(!overflow&&i<minimum)?'':button('removeSpec','','plain danger','trash-2',
        'data-index="'+(i+1)+'" aria-label="删除'+prefix+'" title="删除'+prefix+'"')
      return '<div class="detailGrid specRow">'+detailInput(prefix+'名称',name)+detailInput(prefix+'值',value)+remove+'</div>'
    }).join('')
    if(readOnly)return
    const add=$('[data-op=addSpec]')
    add.disabled=limit!==null&&rows.length>=limit
    $('#specLimit').textContent=limit===null?(template?'上限待确认':'未选类目'):
      limit===0?'不支持自定义规格':'类目上限 '+limit+' 组'
    const note=$('.specNote')
    note.classList.toggle('bad',overflow)
    note.textContent=overflow?specLimitError(inputValues(),template):
      rows.length>2?'店铺草稿脚本仅支持前两组，超出时仅可保存在中台。':
      template&&limit===null?'模板未提供规格上限，可在「商品属性」中更新平台模板。':''
  }
  function addSpec(){
    const box=$('#specRows'),limit=specLimit(template)
    if(limit!==null&&box.childElementCount>=limit)return
    renderSpecs([...specValues(),['','']])
    const row=box.lastElementChild
    row.scrollIntoView({block:'nearest'})
    row.querySelector('input').focus({preventScroll:true})
  }
  function removeSpec(buttonEl){
    const rows=specValues()
    const index=Number(buttonEl.dataset.index)-1
    const filled=filledSpec(rows[index])
    if(filled&&!confirm('确定删除规格'+buttonEl.dataset.index+'吗？'))return
    rows.splice(index,1)
    renderSpecs(rows)
    const box=$('#specRows')
    if(filled)ctx.dirty=true
    message('')
    const next=box.children[index]||box.lastElementChild
    const focus=next?.querySelector('input')||$('[data-op=save]')
    focus.focus({preventScroll:true})
  }
  function logistics(){
    const flag=String(stored[sensitivityFlag]??''),names=sensitivityNames(stored)
    const disabled=readOnly?' disabled':''
    return '<section class="logistics"><div class="sectionHead"><h2>物流与合规</h2></div>'+
      '<fieldset><legend>是否敏感品</legend><div class="sensitiveFlags">'+
      [['0','非敏感品'],['1','敏感品']].map(([v,label])=>'<label><input type="radio" name="sensitive" value="'+v+'"'+(v===flag?' checked':'')+disabled+'>'+label+'</label>').join('')+
      (!flag&&readOnly?'<small>未记录</small>':'')+'</div></fieldset>'+
      '<div id="sensitiveMore"><fieldset><legend>敏感属性 <small>可多选</small></legend><div class="sensitiveTypes">'+
      sensitiveTypes.map(({name})=>'<label><input type="checkbox" value="'+name+'"'+(names.includes(name)?' checked':'')+disabled+'>'+name+'</label>').join('')+
      '</div></fieldset><div class="sensitiveLimits">'+limitNames.map(name=>'<div hidden>'+detailInput(name)+'<small></small></div>').join('')+'</div>'+
      '<div id="limitNote" role="status"></div></div>'+
      '<div class="protocol"><div>合规协议 <small>'+(readOnly?'上架时记录':'全部商品统一使用')+'</small></div>'+
      '<div>'+Object.keys(agreement).map(name=>detailInput(name)).join('')+'</div></div></section>'
  }
  function shipping(){
    const flag=$('[name=sensitive]:checked')?.value||''
    const names=flag==='1'?all('.sensitiveTypes input:checked').map(el=>el.value):[]
    return {[sensitivityFlag]:flag,'敏感属性':names.join('、')}
  }
  function showLimits(){
    const fields=shipping(),names=sensitivityNames(fields)
    $('#sensitiveMore').hidden=fields[sensitivityFlag]!=='1'
    const limits=sensitiveLimits(names,angleExempt)
    for(const el of all('.sensitiveLimits input')){
      const rule=limits.get(el.name),box=el.closest('div')
      box.hidden=!rule
      el.disabled=!rule
      if(!rule)continue
      box.lastElementChild.textContent='大于 0，最高 '+rule.max+'，'+(rule.precision?'最多 '+rule.precision+' 位小数':'仅整数')
    }
    const note=$('#limitNote')
    note.textContent=''
    if(!readOnly&&names.includes('刀具')){
      if(!category)note.textContent='选择末级类目后核对是否免填角度。'
      else if(checkedCategory!==category.id){
        checkedCategory=category.id
        const cid=checkedCategory
        note.textContent='正在核对类目补填要求…'
        api('catalog',{action:'limits',cid}).then(result=>{
          if(cid!==category?.id||!root.isConnected)return
          angleExempt=result.angleExempt
          showLimits()
        }).catch(()=>{
          if(cid===category?.id&&shipping()['敏感属性'].includes('刀具'))note.textContent='暂时无法核对类目豁免，请补填角度。'
        })
      }else if(angleExempt)note.textContent='当前类目免填角度。'
    }
  }
  function renderDetails(){
    const group=(existing?.pending||existing?.sourceFolder)&&existing.group
    const title=group||existing?.chineseName||existing?.title||'手动新建'
    const info=group?[existing.originalName]:[existing?.originalCode,existing?.originalName,existing?.sequence&&'序号 '+existing.sequence,existing?.brand]
    if(existing?.photos)info.push(existing.photos+' 张图片')
    const thumb=existing?.photos&&existing?.id?'/thumb?id='+existing.id:existing?.cover
    const meta=readOnly?existing.code:info.filter(Boolean).join(' · ')||existing?.group||existing?.code||''
    root.className='editor'
    root.innerHTML='<header class="detailHead"><h2 id="detailHeading">商品详细信息</h2>'+
      (thumb?'<img alt="" src="'+esc(thumb)+'">':'')+
      '<div class="detailIdentity"><b title="'+esc(title)+'">'+esc(title)+'</b><small title="'+esc(meta)+'">'+esc(meta)+'</small></div>'+
      button('cancel','','square plain','x','aria-label="关闭商品详细信息"')+'</header>'+
      '<div class="detailScroll"><div class="detailLayout">'+
      '<section id="categories" class="catalogColumn"></section>'+
      '<div class="goodsColumn"><datalist id="brandOptions"></datalist>'+detailSections.slice(0,2).map(detailSection).join('')+'</div>'+
      '<section class="properties"><h2>商品属性</h2><p>选择末级类目后，可填写该类目的必填和选填属性。</p></section>'+
      '<div class="catalogColumn">'+logistics()+'</div>'+
      '<div class="goodsColumn">'+detailSections.slice(2).map(detailSection).join('')+'</div></div></div>'+
      '<footer class="editorFoot"><span id="progress"></span><span id="saveError" role="alert"></span><span class="push"></span>'+
      button('cancel',readOnly?'关闭':'取消')+(readOnly?'':button('save',existing?.pending?'保存并加入预上架':'保存草稿','primary','check'))+'</footer>'
    const indices=[...new Set([1,2,...savedSpecNames.map(specNumber)])].sort((a,b)=>a-b)
    renderSpecs(indices.map(n=>[String(stored['规格'+n+'名称']??''),String(stored['规格'+n+'值']??'')]))
    updateVolume()
    showLimits()
    if(readOnly){
      $('#categories').innerHTML='<h2>商品类目</h2><p>'+esc(stored['类目路径']||'未记录')+'</p>'
      // 上架记录只读，保持历史名称和值，不套用当前平台的必填规则。
      const lines=(stored['类目属性']||'').split(/\r?\n/).filter(line=>line.trim())
      $('.properties').innerHTML='<h2>商品属性</h2>'+(lines.length?'<div class="propertyPanel propGrid">'+lines.map(line=>{
        const i=line.search(/[=＝]/)
        return '<div><div class="propertyName">'+esc(i>0?line.slice(0,i):'')+'</div><div class="recordedValue">'+esc(line.slice(i>0?i+1:0))+'</div></div>'
      }).join('')+'</div>':'<p>未记录</p>')
      $('#progress').textContent='已上架记录 · 只读'
    }
    root.oninput=e=>{
      if(!readOnly&&e.target.matches('[data-prop-text]')){
        const key=e.target.closest('.attribute').dataset.key,value=e.target.value.trim()
        answers=edited(template.props,{...answers,[key]:value?[{id:'',label:value}]:[]})
        touchedProps.add(key)
        const field=e.target.closest('.attribute')
        field.querySelector('.propError').hidden=!!value||field.dataset.required!=='true'
        ctx.dirty=true
        message('')
        const visible=active(template.props,answers)
        progress(visible)
        if(visible.length!==$('#properties').childElementCount){
          const cursor=e.target.selectionStart
          renderFields()
          const input=all('.attribute').find(a=>a.dataset.key===key)?.querySelector('[data-prop-text]')
          input?.focus({preventScroll:true})
          input?.setSelectionRange(cursor,cursor)
        }
        return
      }
      if(!readOnly&&e.target.matches('.logistics input[type=checkbox],.logistics input[type=radio]')){
        ctx.dirty=true
        message('')
        showLimits()
        return
      }
      if(!e.target.matches('[data-detail]')||readOnly)return
      ctx.dirty=true
      message('')
      e.target.removeAttribute('aria-invalid')
      if(e.target.name==='品牌'&&template)renderFields(true)
      else updateVolume()
    }
  }
  function updateVolume(){
    const volume=volumeCm3(inputValues())
    $('#volume').textContent=volume?volume+' cm³':'— cm³'
  }
  const common=id=>index.get(id)
  const picked=()=>live?(chain.at(-1)?.leaf?chain.at(-1):null):[...index.values()].find(c=>samePath(c.path,selected))
  const errorBox=msg=>'<div class="editorError" role="alert">'+icon('circle-alert',16)+esc(msg)+'</div>'
  const loadingBox=msg=>'<div class="loadingLine" role="status">'+icon('loader-circle',16)+esc(msg)+'</div>'
  const successBox=msg=>'<div class="editorSuccess" role="status">'+icon('circle-check',16)+esc(msg)+'</div>'
  function showFeedback(selector,html,reveal=false){
    const panel=$(selector)
    panel.innerHTML=html
    if(!reveal||!panel.isConnected)return
    // 按钮靠近弹窗底栏时让提示完整可见，等待期间已滚到别处则不打断用户。
    const view=$('.detailScroll').getBoundingClientRect()
    const heading=panel.previousElementSibling.getBoundingClientRect()
    if(heading.top<view.bottom&&heading.bottom>view.top)panel.scrollIntoView({block:'nearest'})
  }
  function setBusy(value,disableSave=value){
    busy=value
    $('[data-op=save]').disabled=disableSave
    for(const b of all('[data-op=sync],[data-op=syncCategories]'))b.disabled=value
    for(const el of all('.catalogModes,.shortcuts,#picker,#properties,.specActions,#specRows'))el.inert=value
  }

  async function start(){
    $('#categories').innerHTML='<div class="fetching">正在加载商品类目…</div>'
    $('[data-op=save]').disabled=true
    try{
      const {cats}=await api('catalog',{action:'list'})
      for(const c of cats)index.set(c.id,c)
      const oldPath=existing?.fields?.['类目路径']?.split(/\s*[>＞]\s*/)
      const oldCat=common(existing?.draft?.cid||String(stored['叶子类目ID']||''))||oldPath&&cats.find(c=>samePath(c.path,oldPath))
      if(oldCat){
        selected=[...oldCat.path]
        category=oldCat
        answers=existing.draft?.answers||{}
        renderPicker()
        await loadFields(oldCat,{initial:true})
      }else{
        selected=(common(recent[0])||common('20308')||cats[0]).path.slice(0,-1)
        renderPicker()
        $('[data-op=save]').disabled=false
      }
    }catch(e){
      $('#categories').innerHTML=errorBox(e.message)+button('start','重新加载')
    }
  }
  function renderPicker(query=''){
    const top=[...new Set(['20308',...index.keys()])].map(common).filter(Boolean).slice(0,5)
    const history=[...new Set(recent)].map(common).filter(Boolean).slice(0,4)
    const quick=history.length?history:top
    $('#categories').innerHTML='<div class="categoryBody"><div class="sectionHead"><h2>商品类目</h2><div class="catalogModes">'+
      button('local','常用类目',live?'':'current')+button('live','平台类目',live?'current':'')+'</div>'+
      button('syncCategories','更新平台模板','link','refresh-cw','title="从 Temu 逐级更新当前类目路径"')+'</div>'+
      '<div id="catMessage"></div>'+
      '<div class="categorySearch field">'+icon('search')+'<input type="search" id="query" autocomplete="off" placeholder="输入类目名称或类目 ID 搜索" aria-label="搜索类目">'+
      '<small>'+index.size+' 个已收录类目</small></div>'+
      '<div class="shortcuts"><small>'+icon(history.length?'history':'badge-check',15)+(history.length?'最近使用':'常用推荐')+'</small>'+
      quick.map(c=>button('quick',esc(c.path.at(-1)),'','', 'data-cid="'+c.id+'" title="'+esc(c.path.join(' > '))+'"')).join('')+'</div>'+
      '<div id="picker" class="picker"></div>'+
      '<div id="crumbs"></div></div>'
    $('#query').value=query
    $('#query').oninput=renderTree
    $('#query').onkeydown=e=>{
      if(e.key==='Escape'&&e.target.value){e.preventDefault();e.target.value='';renderTree()}
      if(e.key==='Enter'&&$('.hit'))$('.hit').click()
    }
    renderTree()
  }
  function columnItems(level){
    if(live)return nodes[level]||[]
    const seen=new Map(),prefix=selected.slice(0,level)
    for(const c of index.values()){
      const name=c.path[level]
      if(!name||!starts(c.path,prefix)||seen.has(name))continue
      seen.set(name,{name,leaf:level===c.path.length-1,id:c.id})
    }
    return [...seen.values()]
  }
  function renderTree(){
    const tree=$('#picker')
    if(!tree)return
    const query=$('#query').value.trim().toLowerCase()
    const c=picked()
    $('#crumbs').innerHTML=category&&template?'<span>当前类目</span><b>'+pathText(category.path)+'</b><small>ID '+esc(category.id)+'</small>':
      '<span>请选择末级类目</span>'
    tree.classList.toggle('searching',!!query)
    if(query){
      const words=query.split(/\s+/)
      const hits=[...index.values()].filter(c=>words.every(w=>(c.path.join(' ')+' '+c.id).toLowerCase().includes(w)))
      tree.innerHTML=hits.length?hits.map(h=>button('quick','<span>'+pathText(h.path)+'</span><small>ID '+esc(h.id)+'</small>','hit','','data-cid="'+h.id+'"')).join(''):
        '<div class="noneFound">未找到该类目，请换个关键词或在平台类目中查找。</div>'
      return
    }
    let columns=''
    const length=selected.length+(c?0:1)
    for(let i=0;i<Math.max(3,length);i++){
      const entries=i<length?columnItems(i):[]
      const choices=entries.map((n,j)=>{
        const on=selected[i]===n.name
        return button('pick','<span>'+esc(n.name)+'</span>'+(n.leaf?(on?icon('check',16):''):icon('chevron-right',14)),
          on?'picked':'','', 'data-level="'+i+'" data-index="'+j+'" aria-pressed="'+on+'" title="'+esc(n.name)+'"')
      }).join('')
      columns+='<section class="catColumn"><h3>'+('一二三四五六七八九十'[i]||i+1)+'级类目</h3><div>'+(choices||'<small>'+(busy&&i===length-1?'正在加载…':c?'已选到末级':'请先选择上一级')+'</small>')+'</div></section>'
    }
    tree.innerHTML=columns
    for(const b of all('.catColumn .picked')){
      if(b.offsetTop+b.offsetHeight>b.parentElement.clientHeight)b.parentElement.scrollTop=b.offsetTop-50
    }
    tree.scrollLeft=tree.scrollWidth
  }
  async function platform(parent=null,refresh=false){
    const depth=parent?.path.length||0
    const columns=nodes.slice(0,depth)
    const branch=parent?chain.slice(0,depth-1).concat(parent):[]
    const path=refresh?selected:[]
    const leaf=refresh?picked():null
    const saveDisabled=$('[data-op=save]').disabled
    setBusy(true)
    try{
      // 常用类目只记录末级 ID。逐级匹配上级名称，整条路径读取成功后再切换列表。
      do{
        const level=columns.length
        showFeedback('#catMessage',loadingBox(refresh?'正在更新商品类目，读取第 '+(level+1)+' 级…':'正在读取平台类目…'),refresh)
        const {nodes:items}=await api('catalog',{action:'children',cid:branch.at(-1)?.id||'0',refresh})
        if(!root.isConnected)return
        if(!items?.length)throw Error('平台未返回可选类目。')
        columns.push(items)
        if(level>=path.length)break
        const last=level===path.length-1
        const id=live?chain[level]?.id:last&&leaf?.id
        const next=items.find(n=>id?n.id===id:n.name===path[level])
        if(!next||next.leaf!==(last&&!!leaf))throw Error('当前路径已变更，请在「平台类目」中重新选择。')
        branch.push(next)
      }while(!branch.at(-1).leaf)
      live=true
      nodes=columns
      chain=branch
      selected=chain.map(n=>n.name)
      for(const column of nodes)for(const node of column)if(node.leaf)index.set(node.id,node)
      if(category)category=common(category.id)
      renderPicker(refresh?$('#query').value:'')
      if(refresh)showFeedback('#catMessage',successBox('商品类目更新成功，已同步当前路径的 '+nodes.length+' 级类目。'),true)
    }catch(e){
      showFeedback('#catMessage',errorBox((refresh?'商品类目更新失败。':'')+e.message+' 已保留原类目。'),refresh)
    }finally{setBusy(false,saveDisabled)}
  }
  function selectQuick(id){
    selected=[...common(id).path]
    live=false
    renderPicker()
    return loadFields(common(id))
  }
  async function loadFields(cat,{refresh=false,initial=false}={}){
    if(!cat||busy)return
    const changed=category&&category.id!==cat.id
    if(changed&&Object.keys(answers).length&&!confirm('更换类目将清空当前属性，确定继续吗？')){
      live=false;selected=[...category.path];renderPicker();return
    }
    setBusy(true)
    message('')
    const force=refresh||live
    const target=refresh?'#propMessage':'#catMessage'
    showFeedback(target,loadingBox(refresh?'正在更新商品属性模板…':'正在读取属性模板…'),refresh)
    try{
      const tpl=!force&&!changed&&template?template:await api('catalog',{action:'template',cid:cat.id,refresh:force})
      if(!root.isConnected)return
      if(refresh&&(tpl.fallback||tpl.source!=='temu'||!tpl.props?.length))throw Error(tpl.fallback||'未获取到最新平台模板。')
      const unchanged=tpl.updated&&tpl.updated===template?.updated
      let current=changed?{}:answers
      if(fromExisting&&existing?.fields&&!existing.draft&&!changed){
        current=fromText(tpl.props,existing.fields['类目属性']||'')
      }
      const clean=changed?{}:remapAnswers(tpl.props,current,template?.props,fromExisting?existing?.fields?.['类目属性']:'')
      if(Object.values(current).flat().length>Object.values(clean).flat().length){
        if(!confirm('有原属性不适用于当前模板。继续后，请核对属性再保存。')){
          if(!template){category=null;renderPicker()}
          else if(refresh)showFeedback(target,errorBox('已取消应用新模板，原属性已保留。保存前请重新更新模板。'),true)
          else $(target).replaceChildren()
          return
        }
      }
      fromExisting=false
      if(!initial&&(changed||!template))ctx.dirty=true
      if(changed)touchedProps.clear()
      if(checkedCategory!==cat.id){angleExempt=false;checkedCategory=null}
      category=cat;template=tpl;answers=clean
      renderSpecs()
      const brandProp=tpl.props.find(p=>isBrand(p.name))
      if(brandProp&&answers[brandProp.key]?.length&&!$('[name="品牌"]').value)$('[name="品牌"]').value=answers[brandProp.key][0].label
      showLimits()
      if(!refresh)$(target).replaceChildren()
      fields()
      if(refresh)showFeedback(target,successBox('商品属性模板更新成功，'+(unchanged?'已是最新版本。':'共 '+tpl.props.length+' 项（含关联属性）。')),true)
    }catch(e){
      showFeedback(target,errorBox(refresh?'商品属性模板更新失败。'+e.message+' 已保留原属性。':e.message),refresh)
    }finally{
      setBusy(false,!template)
      if(template&&category?.id!==cat.id){
        const feedback=$(target).innerHTML
        live=false;selected=[...category.path];renderPicker()
        $('#catMessage').innerHTML=feedback
      }
      renderTree()
    }
  }
  function fields(){
    const source=template.source
    const sourceLabel=source==='history'?'历史商品选项':source==='snapshot'?'Temu 模板快照':'Temu 平台模板'
    const note=source==='history'?'选项来自已采集的商品，可能不完整。可以搜索或输入其他值，必填规则以平台模板为准。':
      '请如实填写商品属性信息，如出现描述不符等违规情形，平台方有权依据商家协议及商家规则规定采取包括但不限于商品下架、禁售等处理措施。'
    $('.properties').innerHTML='<h2>'+(source==='history'?'':'<strong aria-hidden="true">*</strong>')+'商品属性</h2><div class="propertyBody">'+
      '<div class="attributeNote"><i aria-hidden="true">!</i>'+note+'</div>'+
      '<div class="propertyPanel"><div class="sectionHead"><div id="propStats" aria-live="polite"></div>'+
      '<div class="inline"><small>'+sourceLabel+'</small>'+button('sync','更新平台模板','link','refresh-cw')+'</div></div>'+
      '<div id="propMessage">'+(template.fallback?errorBox(template.fallback+' 当前使用'+sourceLabel+'。'):'')+'</div>'+
      '<div id="properties" class="propGrid"></div></div></div>'
    renderFields()
  }
  function renderFields(typingBrand=false){
    focusKey=null
    const brandProp=active(template.props,answers).find(p=>isBrand(p.name))
    const brandInput=$('[name="品牌"]')
    if(brandProp){
      const choice=brandChoice(brandProp,answers,brandInput.value.trim())
      answers=edited(template.props,{...answers,[brandProp.key]:choice?[choice]:[]})
    }
    if(!typingBrand){
      $('#brandRequired').hidden=!brandProp?.required
      $('#brandOptions').innerHTML=brandProp?options(brandProp,answers).map(v=>'<option value="'+esc(v.label)+'"></option>').join(''):''
    }
    const visible=active(template.props,answers)
    progress(visible)
    // 仅调整显示顺序。必填和选填同时展开，保留各自的模板顺序以及原有存档顺序。
    const ordered=visible.filter(p=>p.required).concat(visible.filter(p=>!p.required))
    $('#properties').innerHTML=ordered.map(propertyField).join('')
  }
  function progress(visible){
    const required=visible.filter(p=>p.required)
    const complete=required.filter(p=>answers[p.key]?.length).length
    const count=visible.filter(p=>answers[p.key]?.length).length
    const historical=template.source==='history'
    $('#progress').innerHTML='属性已填 <b>'+count+' / '+visible.length+'</b> 项'
    const ratio=count/Math.max(1,visible.length)
    const level=ratio>=0.8?3:ratio>=0.5?2:1
    const optional=visible.length-required.length
    const counts=historical?'':'<div class="propCounts">必填 '+complete+' / '+required.length+
      (optional?button('findOptional','选填 '+(count-complete)+' / '+optional,'link','','title="定位到选填属性"'):'<span>选填 0 / 0</span>')+'</div>'
    $('#propStats').innerHTML='<div class="propRate"><b>属性填写率（'+count+'/'+visible.length+'）</b>'+
      '<span class="rateLevel" data-level="'+level+'"><span role="progressbar" aria-label="属性填写进度" aria-valuemax="'+Math.max(1,visible.length)+'" aria-valuenow="'+count+'"><i></i><i></i><i></i></span>'+['','低','中','高'][level]+'</span>'+
      counts+'</div><small>完整并准确地填写属性有利于商品在搜索和推荐中露出</small>'
  }
  function findOptional(){
    const fields=all('.attribute[data-required="false"]')
    const field=fields.find(el=>!answers[el.dataset.key]?.length)||fields[0]
    field?.scrollIntoView({block:'center'})
    field?.querySelector('.choice,[data-prop-text]')?.focus({preventScroll:true})
  }
  const english=(en,zh)=>en&&en!==zh?' <small lang="en">'+esc(en)+'</small>':''
  function propertyField(p){
    const values=answers[p.key]||[], label=values.map(v=>v.label).join('、')
    const name=esc(p.name),brand=isBrand(p.name),platform=template.source!=='history'
    const hint=p.chooseTitle||(p.max>1?'请选择（最多 '+p.max+' 项）':p.free&&!brand?'请选择或输入':'请选择')
    const tags=[!p.required&&platform?'选填':'',p.sale?'销售属性':p.sku?'SKU 属性':'',p.max>1?'多选':''].filter(Boolean)
    const note=p.note?'<span class="propHelp" tabindex="0" role="note" aria-label="'+esc(p.note)+'">'+icon('info',14)+'<span>'+esc(p.note)+'</span></span>':''
    const brandHelp=brand&&platform?'<span class="brandHelp">若未找到商标，可'+button('brandHelp','新增商标资质','link','','aria-expanded="false"')+'</span>':''
    const instructions=brandHelp?'<small class="brandInstructions" hidden>请使用主账号打开 <a href="https://agentseller.temu.com/goods/list" target="_blank" rel="noopener noreferrer">Temu 商品列表</a>，点击「编辑」，在「商品属性」中新增商标资质。</small>':''
    const control=textProperty(p)?
      '<input data-prop-text aria-label="'+name+'" maxlength="'+propertyLimit(p)+'" value="'+esc(label)+'" placeholder="'+esc(p.numberTitle||'请输入')+'" autocomplete="off">':
      '<div class="choiceBox">'+button('open','<span>'+esc(label||hint)+'</span>'+icon('chevron-down',14),'choice '+(label?'hasValue':''),'','aria-label="'+name+'" title="'+esc(label||hint)+'" aria-expanded="false"')+
      (values.length?button('clear',icon('x',13),'clearProp plain','','aria-label="清空'+name+'"'):'')+'</div>'
    const invalid=p.required&&!values.length&&touchedProps.has(p.key)
    return '<div class="attribute" data-key="'+esc(p.key)+'" data-required="'+!!p.required+'">'+
      '<div class="propertyName"><span>'+(p.required?'<strong aria-hidden="true">*</strong>':'')+name+(p.units?.length?'（'+esc(p.units.join('/'))+'）':'')+
      english(p.en,p.name)+note+'</span>'+(tags.length?'<small class="propTags">'+tags.join(' · ')+'</small>':'')+brandHelp+'</div><div>'+control+
      '<small class="propError" role="alert"'+(invalid?'':' hidden')+'>'+name+'不能为空</small>'+instructions+'</div></div>'
  }
  function closeMenu(){
    const menu=$('.propertyMenu')
    if(menu)menu.remove()
    const opened=$('.choice[aria-expanded=true]')
    if(opened)opened.setAttribute('aria-expanded','false')
    focusKey=null
  }
  function openMenu(key,buttonEl){
    const same=focusKey===key
    closeMenu()
    if(same)return buttonEl.focus({preventScroll:true})
    focusKey=key
    const prop=template.props.find(p=>p.key===key)
    const parent=buttonEl.closest('.choiceBox')
    buttonEl.setAttribute('aria-expanded','true')
    const menu=document.createElement('div')
    menu.className='propertyMenu'
    const selected=(answers[key]||[]).map(a=>a.label).join('、')
    menu.innerHTML='<input aria-label="搜索'+esc(prop.name)+'" autocomplete="off" placeholder="'+esc(selected||(prop.free?'搜索或输入属性值':'请选择'))+'" maxlength="250">'+
      button('open','','plain closeOptions','chevron-down','aria-label="收起选项" tabindex="-1"')+'<div class="values"></div>'
    parent.append(menu)
    const input=menu.querySelector('input')
    const popup=menu.querySelector('.values')
    let cursor=0
    function paint(){
      const term=input.value.trim()
      const needle=term.toLowerCase()
      const values=options(prop,answers).filter(v=>v.label.toLowerCase().includes(needle)||v.en?.toLowerCase().includes(needle))
      if(prop.free&&term&&!values.some(v=>v.label===term))values.push({label:term,id:''})
      popup.innerHTML=values.map(v=>{
        const on=answers[key]?.some(a=>a.label===v.label)
        const text=esc(v.id?v.label:'使用「'+v.label+'」')
        return '<button type="button" class="valueOption '+(on?'selected':'')+'" aria-label="'+text+'" aria-pressed="'+!!on+'" tabindex="-1"'+
          (v.note?' title="'+esc(v.note)+'"':'')+'><span>'+text+english(v.en,v.label)+(v.note?icon('info',13):'')+'</span>'+(on?icon('check',15):'')+'</button>'
      }).join('')||'<small>'+(prop.free?'输入后按回车确认':'没有匹配的选项')+'</small>'
      cursor=0
      const list=[...menu.querySelectorAll('.valueOption')]
      popup.scrollTop=0
      if(!term&&prop.max===1&&selected){
        cursor=Math.max(0,values.findIndex(v=>v.label===selected))
        if(list[cursor])popup.scrollTop=list[cursor].offsetTop-popup.clientHeight/2
      }
      for(const [i,b] of list.entries())b.onclick=()=>{
        const v=values[i],old=answers[key]||[]
        const has=old.some(a=>a.label===v.label)
        if(prop.max>1&&!has&&old.length>=prop.max)return message('最多选择 '+prop.max+' 项')
        const newValues=has&&prop.max>1?old.filter(a=>a.label!==v.label):[...(prop.max>1?old:[]),{id:v.id,label:v.label}]
        change(key,newValues)
        if(prop.max>1){
          const next=all('.attribute').find(a=>a.dataset.key===key)?.querySelector('.choice')
          if(next)openMenu(key,next)
        }
      }
      menu.onkeydown=e=>{
        if(e.isComposing)return
        if(e.key==='Escape'){e.preventDefault();closeMenu();buttonEl.focus()}
        if(e.target!==input)return
        if(e.key==='Enter'&&list.length){e.preventDefault();list[cursor].click()}
        if(['ArrowDown','ArrowUp'].includes(e.key)&&list.length){
          e.preventDefault()
          list[cursor].classList.remove('current')
          cursor=(cursor+(e.key==='ArrowDown'?1:-1)+list.length)%list.length
          list[cursor].classList.add('current')
          list[cursor].scrollIntoView({block:'nearest'})
        }
      }
      if(list.length)list[cursor].classList.add('current')
    }
    input.oninput=paint
    paint()
    const rect=buttonEl.getBoundingClientRect()
    const bounds=$('.detailScroll').getBoundingClientRect()
    const below=bounds.bottom-rect.bottom,above=rect.top-bounds.top
    if(below<popup.offsetHeight+5&&above>below)menu.classList.add('up')
    popup.style.maxHeight=Math.min(212,Math.max(80,Math.max(above,below)-6))+'px'
    popup.scrollIntoView({block:'nearest'})
    input.focus({preventScroll:true})
  }
  function change(key,values){
    const prop=template.props.find(p=>p.key===key)
    touchedProps.add(key)
    if(prop&&isBrand(prop.name))$('[name="品牌"]').value=values[0]?.label||''
    answers=edited(template.props,{...answers,[key]:values})
    ctx.dirty=true
    message('')
    renderFields()
    all('.attribute').find(a=>a.dataset.key===key)?.querySelector('.choice')?.focus({preventScroll:true})
  }
  async function save(){
    const details={}
    const transport=shipping()
    const limit=specLimit(template)
    if(limit!==null&&$('#specRows').childElementCount>limit)renderSpecs()
    const values=inputValues()
    const specError=specLimitError(values,template)
    if(specError){
      $('.specNote').scrollIntoView({block:'nearest'})
      return message(specError)
    }
    // 保存接口只接收变化的字段，已删行的旧字段要显式清空。
    for(const name of savedSpecNames)if(!Object.hasOwn(values,name))details[name]=''
    const issue=logisticsError({...values,...transport},angleExempt)
    if(issue){
      const el=$('[name="'+issue[0]+'"]')||$('.sensitiveTypes input')
      el.focus()
      return message(issue[1])
    }
    for(const [name,value] of Object.entries(transport)){
      if(value!==String(stored[name]??''))details[name]=value
    }
    for(const el of all('[data-detail]')){
      if(el.disabled||el.readOnly)continue
      const value=el.value.trim()
      if(el.name==='品牌'&&value&&template){
        const prop=active(template.props,answers).find(p=>isBrand(p.name))
        if(prop&&!brandChoice(prop,answers,value)){
          el.setAttribute('aria-invalid','true')
          el.focus()
          return message('请从当前类目支持的品牌中选择')
        }
      }
      if(value===String(stored[el.name]??'').trim())continue
      details[el.name]=value
      const error=detailError(el.name,value)
      if(error){
        el.setAttribute('aria-invalid','true')
        el.focus()
        return message(error)
      }
    }
    ctx.saving=true
    const b=$('[data-op=save]')
    const label=b.innerHTML
    b.disabled=true
    b.textContent='保存中…'
    $('.detailScroll').inert=true
    try{
      const result=await commit({id:existing?.id,rev:existing?.rev,cid:category?.id,answers,version:template?.updated||template?.source,details})
      ctx.dirty=false
      await done(result)
    }catch(e){
      message(e.message)
    }finally{ctx.saving=false;b.disabled=false;b.innerHTML=label;$('.detailScroll').inert=false}
  }
  root.onclick=async e=>{
    const b=e.target.closest('button[data-op]')
    if(!b||ctx.saving)return
    const op=b.dataset.op
    if(op==='cancel')return cancel()
    if(readOnly||busy)return
    if(op==='addSpec')return addSpec()
    if(op==='removeSpec')return removeSpec(b)
    if(op==='start')return start()
    if(op==='local'){live=false;selected=[];renderPicker()}
    if(op==='live')return platform()
    if(op==='syncCategories')return platform(null,true)
    if(op==='quick')return selectQuick(b.dataset.cid)
    if(op==='pick'){
      $('#catMessage').replaceChildren()
      const level=Number(b.dataset.level),chosen=columnItems(level)[Number(b.dataset.index)]
      if(live&&!chosen.leaf)return platform(chosen)
      if(live)chain=chain.slice(0,level).concat(chosen)
      selected=selected.slice(0,level).concat(chosen.name)
      renderTree()
      if(chosen.leaf)return loadFields(picked())
    }
    if(op==='sync')return loadFields(category,{refresh:true})
    if(op==='findOptional')return findOptional()
    if(op==='brandHelp'){
      const help=b.closest('.attribute').querySelector('.brandInstructions')
      help.hidden=!help.hidden
      b.setAttribute('aria-expanded',String(!help.hidden))
    }
    if(op==='open')openMenu(b.closest('.attribute').dataset.key,b.closest('.choiceBox').querySelector('.choice'))
    if(op==='clear')change(b.closest('.attribute').dataset.key,[])
    if(op==='save')return save()
  }
  root.onfocusout=e=>{
    if(e.target.closest('.attribute')&&!e.target.closest('.attribute').contains(e.relatedTarget))closeMenu()
  }
  root.onpointerdown=e=>{if(!e.target.closest('.attribute'))closeMenu()}
  renderDetails()
  if(!readOnly)start()
  return ctx
}
