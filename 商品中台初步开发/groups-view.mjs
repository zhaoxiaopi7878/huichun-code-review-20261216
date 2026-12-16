const jpeg=bytes=>'data:image/jpeg;base64,'+bytes
const reference=row=>({group:row.group,signature:row.signature,manualBrand:row.manualBrand})

export function showListed({root,api,icon,esc,empty,notify,dialog,details}){
  const $=s=>root.querySelector(s)
  root.innerHTML='<section class="panel listed"><div class="tools"><h2>上架记录</h2><span class="push"></span>'+
    '<div class="field">'+icon('search',17)+'<input id="listedQuery" type="search" maxlength="300" aria-label="搜索上架记录" placeholder="搜索独立编码、商品或店铺"></div>'+
    '<button class="square" data-load aria-label="刷新上架记录">'+icon('refresh-cw')+'</button></div>'+
    '<div id="listedRows" aria-live="polite"></div></section>'
  const query=$('#listedQuery'),list=$('#listedRows')
  let rows=[],anchors=[''],ticket=0,timer
  function line(row,i){
    const shops=new Map()
    for(const event of row.events){
      if(!shops.has(event.store))shops.set(event.store,[])
      shops.get(event.store).push(event)
    }
    const latest=row.events[0]
    const kind=latest.kind==='created'?'平台已创建':'草稿箱已核验'
    const times=[...shops.values()].map(events=>{
      const first=events[0]
      return '<section><b>'+esc(first.name)+'</b>'+(first.name===first.store?'':'<small>'+esc(first.store)+'</small>')+
        events.map(e=>'<div><time>'+esc(e.time)+'</time><span>'+(e.kind==='created'?'平台已创建':'草稿箱已核验')+'</span>'+
        (e.source==='首次成功时间'?'':'<small>'+esc(e.source)+'</small>')+'</div>').join('')+'</section>'
    }).join('')
    return '<tr><td class="listedProduct"><b title="'+esc(row.title||row.group)+'">'+esc(row.title||row.group)+'</b><div><span title="'+esc(row.code)+'">'+esc(row.code)+'</span>'+
      '<button data-copy="'+i+'" class="square plain" title="复制独立编码" aria-label="复制独立编码">'+icon('copy',15)+'</button></div></td>'+
      '<td>'+esc(latest.name)+(shops.size>1?' 等 '+shops.size+' 家':'')+'<small>'+kind+'</small></td>'+
      '<td>'+esc(latest.time)+(latest.source==='首次成功时间'?'':'<small>'+esc(latest.source)+'</small>')+'</td>'+
      '<td><div class="listedActions"><button class="link" data-details="'+i+'">查看详情</button><button class="link" data-expand="'+i+'" aria-expanded="false">店铺记录（'+row.events.length+'）'+icon('chevron-down',14)+'</button></div></td></tr>'+
      '<tr hidden id="events'+i+'"><td colspan="4"><div class="listedEvents">'+times+'</div></td></tr>'
  }
  async function load(){
    clearTimeout(timer)
    const id=++ticket
    list.innerHTML='<div class="scanning">正在读取上架记录…</div>'
    try{
      const data=await api('listed',{term:query.value,before:anchors.at(-1)})
      if(id!==ticket||!root.isConnected)return
      rows=data.rows
      list.innerHTML=!rows.length?empty('暂无匹配的上架记录',query.value?'请尝试其他商品或店铺。':'草稿箱核验成功或创建商品成功后，记录将在这里显示。','history'):
        '<div class="scroll"><table><thead><tr><th>商品 / 独立编码</th><th>上架店铺</th><th>最近上架时间（北京）</th><th>操作</th></tr></thead><tbody>'+
        rows.map(line).join('')+'</tbody></table></div><div class="pager">'+(anchors.length===1&&!data.more?'共 '+rows.length+' 件':'第 '+anchors.length+' 页')+
        '<span class="push"></span><button class="square" aria-label="上一页" data-back '+(anchors.length===1?'disabled':'')+'>'+icon('chevron-left',16)+'</button>'+
        '<button class="square" aria-label="下一页" data-forward '+(!data.more?'disabled':'')+'>'+icon('chevron-right',16)+'</button></div>'
    }catch(e){if(id===ticket)list.innerHTML=empty('无法读取上架记录',esc(e.message),'cloud-off')}
  }
  root.onclick=async e=>{
    const b=e.target.closest('button')
    if(!b)return
    const d=b.dataset
    if('details' in d){
      b.disabled=true
      try{
        const data=await api('listed',{id:rows[d.details].id})
        if(b.isConnected)details(data,{readOnly:true})
      }catch(e){notify(e.message)}finally{b.disabled=false}
    }else if('copy' in d){
      const code=rows[d.copy].code
      try{await navigator.clipboard.writeText(code);notify('已复制独立编码')}
      catch{dialog('商品独立编码','<input readonly value="'+esc(code)+'" aria-label="商品独立编码">')}
    }else if('expand' in d){
      const details=$('#events'+d.expand)
      details.hidden=!details.hidden
      b.setAttribute('aria-expanded',String(!details.hidden))
    }else{
      if('back' in d)anchors.pop()
      if('forward' in d)anchors.push(rows.at(-1).id)
      if('load' in d)anchors=['']
      load()
    }
  }
  query.oninput=()=>{ticket++;anchors=[''];clearTimeout(timer);timer=setTimeout(load,250)}
  load()
}

export function showPhotos({dlg,dialog,icon,esc,row,photo,start=0}){
  const count=row.count
  dialog(row.title+' · '+count+' 张图片',
    '<div class="photoStage"><div class="photoCanvas"></div><div class="photoNav">'+
    '<button type="button" class="square" aria-label="上一张">'+icon('chevron-left')+'</button>'+
    '<span aria-live="polite"></span><button type="button" class="square" aria-label="下一张">'+icon('chevron-right')+'</button></div>'+
    '<b>'+esc(row.group)+'</b><small></small></div>','','',true)
  const stage=dlg.querySelector('.photoStage')
  const canvas=stage.querySelector('.photoCanvas'),label=stage.querySelector('small')
  const [back,next]=stage.querySelectorAll('button')
  let index=start,version=0
  async function display(i){
    const request=++version
    index=i
    stage.querySelector('.photoNav span').textContent=(i+1)+' / '+count
    back.disabled=i===0
    next.disabled=i===count-1
    label.textContent=''
    canvas.textContent='正在读取图片…'
    try{
      const {src,name}=await photo(i)
      if(request!==version||!stage.isConnected)return
      label.textContent=name
      const image=new Image()
      image.alt=row.title+' 第 '+(i+1)+' 张'
      image.onerror=()=>{if(request===version)canvas.textContent='图片加载失败'}
      image.src=src
      canvas.replaceChildren(image)
    }catch(e){if(request===version)canvas.textContent=e.message}
  }
  back.onclick=()=>display(index-1)
  next.onclick=()=>display(index+1)
  const keys=e=>{
    if(e.key==='ArrowLeft')back.click()
    if(e.key==='ArrowRight')next.click()
  }
  dlg.addEventListener('keydown',keys)
  dlg.addEventListener('close',()=>dlg.removeEventListener('keydown',keys),{once:true})
  display(index)
}

export function showGroups({root,api,icon,esc,notify,empty,dlg,dialog,edit,details,folder,onFolder,onSaved}){
  const ctx={saving:false}
  const $=s=>root.querySelector(s)
  const call=(action,groups)=>api('image-groups',{action,groups,folder})
  const chosen=new Set(),loading=new Set()
  let rows=[],visible=[],page=1,showNames=false
  const size=15
  root.innerHTML='<div class="scanSource">'+icon('folder-open',19)+'<span id="sourcePath"></span>'+
    '<button class="link" data-act="nav" data-id="4">更改目录</button><span class="push"></span>'+
    '<button class="primary" id="rescan">'+icon('folder-search',16)+'读取文件夹图片组</button></div>'+
    '<section class="panel imageQueue"><div id="scanInfo" role="status"></div><div id="scanNotice" role="status"></div>'+
    '<div id="queueActions" hidden><div class="tools">'+
    '<div class="field">'+icon('search',16)+'<input id="groupQuery" type="search" aria-label="搜索图片组" placeholder="搜索图片组、品牌或主营品类"></div>'+
    '<div class="select">'+icon('list-filter',16)+'<select aria-label="筛选图片组"><option value="">全部图片组</option><option value="new">未加入</option><option value="saved">已加入</option><option value="warning">命名待核对</option><option value="unclassified">品类未确定</option></select>'+icon('chevron-down',14)+'</div>'+
    '<span class="push"></span><button id="addGroups" class="primary" disabled></button></div></div>'+
    '<div id="scanList"></div></section><div id="skipped"></div>'
  const info=$('#scanInfo'),list=$('#scanList'),add=$('#addGroups'),query=$('#groupQuery'),filter=$('select')
  const readButton=$('#rescan'),notice=$('#scanNotice'),actions=$('#queueActions')
  function path(){
    $('#sourcePath').textContent=folder||'未设置图片目录'
    $('#sourcePath').title=folder
  }
  function selection(){
    const eligible=visible.filter(row=>!row.saved)
    const head=$('#selectGroups')
    if(head){
      head.disabled=ctx.saving||!eligible.length
      head.checked=!!eligible.length&&chosen.size===eligible.length
      head.indeterminate=!!chosen.size&&!head.checked
    }
    add.disabled=ctx.saving||!chosen.size
    add.innerHTML=ctx.saving?'正在保存图片…':icon('plus',16)+'加入预上架'+(chosen.size?'（'+chosen.size+'）':'')
  }
  function thumbs(row){
    if(row.previewError)return '<span class="previewFault">'+icon('image')+'预览失败</span>'
    return Array.from({length:Math.min(row.count,3)},(_,i)=>{
      const src=row.thumbs?.[i]
      return '<button class="miniPhoto" aria-label="'+esc(row.title)+' 第 '+(i+1)+' 张，共 '+row.count+' 张" data-photo="'+i+'">'+
        (src?'<img src="'+src+'" alt="">':icon('image'))+
        (i===2&&row.count>3?'<span>+'+(row.count-2)+'</span>':'')+'</button>'
    }).join('')
  }
  async function loadThumbs(){
    const pending=visible.filter(row=>!row.thumbs&&!row.previewError&&!loading.has(row))
    if(!pending.length)return
    for(const row of pending)loading.add(row)
    try{
      const results=await call('thumbnails',pending.map(reference))
      pending.forEach((row,i)=>{
        row.thumbs=results[i].images?.map(jpeg)
        row.previewError=results[i].error
      })
    }catch(e){
      for(const row of pending)row.previewError=e.message
    }finally{
      for(const row of pending){
        loading.delete(row)
        const strip=$('[data-row="'+visible.indexOf(row)+'"] .photoStrip')
        if(strip){strip.innerHTML=thumbs(row);strip.title=row.previewError||row.group}
      }
    }
  }
  function businessCell(row){
    const {businessCategory,sceneMatch,sceneName,sceneId}=row
    const review=sceneMatch==='ambiguous'||sceneMatch==='review'
    const label=businessCategory||(review?'待核对':sceneMatch==='unavailable'?'规则不可用':sceneMatch?'未匹配':'待读取')
    const reason={
      id:'按场景编号匹配',name:'按场景名称匹配',unknown:'场景编号暂未收录',unmatched:'图片组名称未命中场景',
      review:'场景品类尚未明确',ambiguous:'匹配到多个品类或编号，请核对场景编号',unavailable:'无法读取主营品类规则'
    }[sceneMatch]||'请重新读取文件夹图片组'
    const hint=[reason,sceneId,sceneName].filter(Boolean).join(' · ')
    return '<td class="groupBusiness" title="'+esc(hint)+'"><span class="'+(businessCategory?'identified':review?'checkScene':'unclassified')+'">'+esc(label)+'</span></td>'
  }
  function line(row,i){
    const {saved,brand,warning,group,status}=row
    const matched=row.path?'<b>'+esc(row.path.split(' > ').at(-1))+'</b><small>已匹配 '+row.countFilled+' 项属性</small>':
      '<span class="queueStatus">'+esc(status)+'</span>'
    return '<tr data-row="'+i+'" class="'+(chosen.has(row)?'chosen':'')+'"><td><input type="checkbox" data-check="'+i+'" aria-label="选择 '+esc(group)+'" '+(chosen.has(row)?'checked ':'')+(saved?'disabled':'')+'></td>'+
      '<td><div class="photoStrip" title="'+esc(row.previewError||group)+'">'+thumbs(row)+'</div></td>'+
      '<td class="groupIdentity"><b title="'+esc(group)+'">'+esc(group)+'</b>'+
      (warning?'<small class="groupWarning">'+icon('info',13)+esc(warning)+'，不影响预上架</small>':'')+'</td>'+
      (showNames?'<td class="originalName" title="'+esc(row.originalName)+'"><span>'+esc(row.originalName||'—')+'</span></td>':'')+
      businessCell(row)+
      '<td class="groupBrand" title="'+esc(brand||'并无明确品牌')+'">'+(brand?esc(brand):'<span class="noBrand">并无明确品牌</span>')+'</td>'+
      '<td class="groupMatch" title="'+esc([row.path,row.attributes].filter(Boolean).join('\n'))+'">'+matched+'</td>'+
      '<td class="groupAction"><div><button class="link" data-details '+(saved?'data-existing':'')+' aria-label="查看商品详细信息">查看详情</button>'+
      (saved?'<span class="green">已加入</span>':'<button class="link" data-add>加入预上架</button>')+'</div></td></tr>'
  }
  function render(keepSelection=false){
    if(!keepSelection)chosen.clear()
    const term=query.value.trim().toLowerCase()
    const found=rows.filter(row=>{
      if(filter.value==='warning'&&!row.warning||filter.value==='unclassified'&&row.businessCategory||
         filter.value==='saved'&&!row.saved||filter.value==='new'&&row.saved)return false
      return !term||[row.group,row.originalName,row.brand,row.businessCategory,row.sceneName,row.sceneId]
        .some(value=>value?.toLowerCase().includes(term))
    })
    const pages=Math.max(1,Math.ceil(found.length/size))
    page=Math.min(page,pages)
    visible=found.slice((page-1)*size,page*size)
    for(const row of chosen)if(!visible.includes(row)||row.saved)chosen.delete(row)
    list.innerHTML=!found.length?empty('未找到图片组','请更换关键词或筛选条件。','folder-search'):
      '<table><thead><tr><th><input id="selectGroups" type="checkbox" aria-label="选择本页未加入的图片组"></th>'+
      '<th>商品图片</th><th>图片组名称</th>'+(showNames?'<th>原品名</th>':'')+'<th>主营品类</th><th>品牌</th><th>类目与属性</th><th>操作</th></tr></thead><tbody>'+
      visible.map(line).join('')+'</tbody></table><div class="pager">共 '+found.length+' 组<span class="push"></span>'+
      (pages>1?'<button data-turn="-1" aria-label="上一页" class="square" '+(page===1?'disabled':'')+'>'+icon('chevron-left')+'</button>'+page+' / '+pages+
      '<button data-turn="1" aria-label="下一页" class="square" '+(page===pages?'disabled':'')+'>'+icon('chevron-right')+'</button>':'')+'</div>'
    selection()
    loadThumbs()
  }
  function display(data){
    folder=data.folder
    onFolder(folder)
    path()
    rows=data.rows
    visible=[]
    chosen.clear()
    actions.hidden=!rows.length
    $('#skipped').replaceChildren()
    info.innerHTML='<h2>图片组清单</h2>'
    if(data.readAt===null){
      list.innerHTML=empty('尚未读取图片组','点击「读取文件夹图片组」，系统会自动保存本次清单和缩略图。','folder-search')
      return
    }
    showNames=rows.some(r=>r.originalName)
    const count=rows.reduce((sum,r)=>sum+r.count,0)
    const time=new Date(data.readAt).toLocaleString('sv-SE')
    info.insertAdjacentHTML('beforeend','<span><b>'+rows.length+'</b> 个图片文件夹 · '+count+' 张图片</span>'+
      '<time>上次读取 '+esc(time)+'</time><small>'+icon('boxes',15)+
      '主营品类已匹配 '+rows.filter(r=>r.businessCategory).length+' 组 · '+
      (data.libraryError?'原品库暂不可用':data.connected?'原品已匹配 '+rows.filter(r=>r.status==='已匹配').length+' 组':'原品库待接入')+'</small>')
    if(data.skipped.length)$('#skipped').innerHTML='<details><summary>另有 '+data.skipped.length+' 个文件夹未加入，查看原因</summary>'+
      data.skipped.map(s=>'<p>'+esc(s.group)+' · '+esc(s.error)+'</p>').join('')+'</details>'
    if(rows.length)render()
    else list.innerHTML=empty('暂无商品图片','请将每件商品的图片放入单独的文件夹，再点击「读取文件夹图片组」。','images')
  }
  async function load(action){
    if(ctx.saving||readButton.disabled)return
    const manual=action==='scan'
    readButton.disabled=actions.inert=list.inert=true
    notice.className=''
    notice.textContent=manual?'正在读取文件夹图片组并保存…':'正在加载已保存的清单…'
    try{
      const data=await call(action)
      if(!root.isConnected)return
      display(data)
      notice.replaceChildren()
      if(manual)notify('已保存本次读取结果，共 '+rows.length+' 组图片')
    }catch(e){
      notice.className='bad'
      notice.textContent=(manual?'读取失败，清单未更新。':'无法加载已保存的清单。')+e.message
    }finally{readButton.disabled=actions.inert=list.inert=false}
  }
  async function save(selected){
    if(ctx.saving||!selected.length)return
    ctx.saving=true
    readButton.disabled=true
    list.inert=query.disabled=filter.disabled=true
    selection()
    try{
      const result=await call('add',selected.map(reference))
      selected.forEach((row,i)=>row.saved=result[i])
      await onSaved()
      render()
      notify('已将 '+selected.length+' 组图片加入预上架商品')
    }catch(e){notify(e.message)}
    finally{
      ctx.saving=false
      list.inert=query.disabled=filter.disabled=readButton.disabled=false
      selection()
    }
  }
  query.oninput=filter.onchange=()=>{page=1;render()}
  readButton.onclick=()=>load('scan')
  add.onclick=()=>save([...chosen])
  list.onchange=e=>{
    if(e.target.id==='selectGroups'){
      for(const box of list.querySelectorAll('[data-check]:enabled'))box.checked=e.target.checked
    }
    chosen.clear()
    for(const box of list.querySelectorAll('[data-check]')){
      if(box.checked)chosen.add(visible[box.dataset.check])
      box.closest('tr').classList.toggle('chosen',box.checked)
    }
    selection()
  }
  list.onclick=async e=>{
    const b=e.target.closest('button')
    if(!b||ctx.saving)return
    if(b.dataset.turn){page+=Number(b.dataset.turn);render();return}
    const row=visible[b.closest('tr').dataset.row]
    if(b.hasAttribute('data-add'))return save([row])
    if(b.hasAttribute('data-details')){
      const afterSave=result=>{
        row.saved={id:result.id,rev:result.rev}
        if(result.brand!==undefined)row.brand=result.brand
        if(result.draft){
          row.path=result.draft.path
          row.countFilled=result.draft.count
          row.attributes=Object.values(result.draft.answers).flat().map(v=>v.label).join('、')
        }
        render(true)
      }
      if(row.saved){
        try{await edit(row.saved,afterSave,row)}catch(error){notify(error.message)}
      }else{
        const existing={...row,pending:true,cover:row.thumbs?.[0],photos:row.count,
          fields:{'类目路径':row.path,'类目属性':row.attributes}}
        details(existing,{afterSave,commit:async edit=>{
          const [result]=await api('image-groups',{action:'add',folder,groups:[reference(row)],edit})
          return result
        }})
      }
      return
    }
    if(b.hasAttribute('data-photo'))showPhotos({dlg,dialog,icon,esc,row,start:Number(b.dataset.photo),photo:async index=>{
      const [result]=await call('preview',[{...reference(row),index}])
      if(result.error)throw Error(result.error)
      return {name:result.name,src:jpeg(result.image)}
    }})
  }
  path()
  load('cached')
  return ctx
}
