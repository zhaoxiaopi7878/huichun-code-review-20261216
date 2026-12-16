// 店铺草稿的只读档案。列表和详情均从中台读取，不查询平台。
const credential=/cookie|authorization|password|passwd|secret|token|sessionid|apikey|accesskey|signature|签名密钥|密码|凭据/i
const sensitive=key=>credential.test(key.replace(/[-_ ]/g,''))
const jsonText=value=>JSON.stringify(value,(key,v)=>sensitive(key)?'已隐藏':v,2)
const missing=value=>value==null||value===''
const historical=d=>d.source==='history'||d.origin==='中台历史'
const verdict=row=>row.verified===false?'<span class="badge ledgerPending">待核对</span>':'<span class="badge success">草稿已核验</span>'

export function showDraftLedger(view){
  const {root,api,icon,esc,empty}=view
  let directory,filter='',generation=0

  function openShop(storeId){
    history.pushState({fromLedger:true},'','#draft-ledger/'+storeId)
    render(storeId)
  }
  function back(){
    if(history.state?.fromLedger)return history.back()
    history.replaceState(null,'','#draft-ledger')
    render()
  }
  function shops(){
    root.innerHTML='<section class="panel ledgerDirectory">'+
      '<div class="tools"><h2>全部店铺 <span role="status"></span></h2><span class="push"></span>'+
      '<div class="field">'+icon('search',17)+'<input id="ledgerShopQuery" type="search" maxlength="255" aria-label="搜索店铺" placeholder="搜索店铺名称或店铺 ID"></div>'+
      '<button class="square" aria-label="刷新店铺列表" title="刷新店铺列表" data-refresh>'+icon('refresh-cw',17)+'</button></div>'+
      (directory.bindingsAvailable?'':'<p class="ledgerNotes">暂时无法读取绑定店铺，仅显示有历史记录的店铺。请稍后刷新。</p>')+
      '<div class="ledgerShops"></div></section>'
    const list=root.querySelector('.ledgerShops'),query=root.querySelector('#ledgerShopQuery')
    const all=directory.stores
    function draw(){
      const term=filter.trim().toLowerCase()
      const found=all.filter(s=>!term||(s.storeName||'').toLowerCase().includes(term)||s.storeId.includes(term))
      root.querySelector('[role=status]').textContent=term?found.length+' / '+all.length:all.length
      if(!found.length){
        list.innerHTML=term?empty('未找到匹配的店铺','请检查店铺名称或店铺 ID。','folder-search'):
          empty('暂无店铺','绑定店铺后即可在这里查看草稿上架记录。','store')
        return
      }
      list.innerHTML='<table aria-label="店铺列表"><thead><tr><th>店铺</th><th>上架记录</th><th>已核验</th><th>待核对</th><th>最近记录（北京）</th><th>操作</th></tr></thead><tbody>'+
        found.map(s=>{
          const name=esc(s.storeName||'店铺名称未记录')
          return '<tr data-shop="'+esc(s.storeId)+'"><td><div class="ledgerShopName"><span>'+icon('store',19)+'</span>'+
            '<div><b>'+name+'</b>'+(!s.bound&&directory.bindingsAvailable?'<em>历史店铺</em>':'')+
            '<small>店铺 ID　'+esc(s.storeId)+'</small></div></div></td>'+
            '<td data-label="上架记录"><b>'+esc(s.total)+'</b></td>'+
            '<td data-label="已核验">'+esc(s.verified)+'</td>'+
            '<td data-label="待核对">'+(s.pending?'<b class="ledgerFlag">'+esc(s.pending)+'</b>':'0')+'</td>'+
            '<td class="ledgerLatest">'+(s.latest?esc(s.latest):'<span>暂无记录</span>')+'</td>'+
            '<td><button type="button" class="link" aria-label="查看 '+name+' 的上架明细">查看明细'+icon('chevron-right',15)+'</button></td></tr>'
        }).join('')+'</tbody></table>'
    }
    query.value=filter
    query.oninput=()=>{filter=query.value;draw()}
    list.onclick=e=>{
      const row=e.target.closest('tr[data-shop]')
      if(row&&(e.target.closest('button')||!window.getSelection()?.toString()))openShop(row.dataset.shop)
    }
    root.querySelector('[data-refresh]').onclick=()=>{directory=null;render()}
    draw()
  }
  async function render(storeId){
    const request=++generation
    if(!directory){
      root.innerHTML='<section class="panel scanning" role="status">正在读取店铺…</section>'
      try{
        const data=await api('draft-ledger',{view:'stores'})
        if(request!==generation||!root.isConnected)return
        directory=data
      }catch(e){
        if(request!==generation||!root.isConnected)return
        root.innerHTML='<section class="panel ledgerRetry">'+empty('无法读取店铺',esc(e.message),'cloud-off')+
          '<button>重新读取</button></section>'
        root.querySelector('button').onclick=()=>render(storeId)
        return
      }
    }
    if(!storeId)return shops()
    const shop=directory.stores.find(s=>s.storeId===storeId)
    if(!shop){
      root.innerHTML='<section class="panel ledgerRetry">'+empty('未找到该店铺','请返回全部店铺重新选择。','store')+
        '<button>返回全部店铺</button></section>'
      root.querySelector('button').onclick=back
      return
    }
    showShop(view,shop,back)
  }
  return render
}

function showShop({root,api,icon,esc,empty,dialog,dlg},shop,back){
  root.innerHTML='<section class="panel draftLedger">'+
    '<div class="ledgerShopHeader"><button type="button" class="link" data-back>'+icon('arrow-left',16)+'返回全部店铺</button>'+
    '<div><h2>'+esc(shop.storeName||'店铺名称未记录')+'</h2><small>店铺 ID　'+esc(shop.storeId)+'</small></div></div>'+
    '<div class="tools">'+
    '<div class="field">'+icon('search',17)+'<input id="ledgerQuery" type="search" maxlength="300" aria-label="搜索草稿上架明细" placeholder="搜索商品、编码、操作人或草稿 ID"></div>'+
    '<div class="select">'+icon('history',16)+'<select id="ledgerSource" aria-label="记录来源"><option value="">全部来源</option><option value="hub">中台投递（含补录）</option><option value="history">其他历史回执</option></select>'+icon('chevron-down',14)+'</div>'+
    '<div class="select">'+icon('check-check',16)+'<select id="ledgerStatus" aria-label="核验与归档"><option value="">全部状态</option><option value="pending">待核对</option><option value="verified">草稿已核验</option><option value="missing">缺少回读</option></select>'+icon('chevron-down',14)+'</div>'+
    '<span class="push"></span><button class="square" data-refresh aria-label="刷新草稿上架明细" title="刷新草稿上架明细">'+icon('refresh-cw',16)+'</button></div>'+
    '<div class="draftSummary"><span role="status"></span><small>草稿已核验不代表商品在售。</small></div>'+
    '<div class="ledgerRows"></div></section>'
  const $=s=>root.querySelector(s)
  const query=$('#ledgerQuery'),source=$('#ledgerSource'),status=$('#ledgerStatus'),list=$('.ledgerRows'),summary=$('[role=status]')
  $('[data-back]').onclick=back
  $('[data-back]').focus({preventScroll:true})
  if(root.getBoundingClientRect().top<0)window.scrollTo(0,0)
  let page=1,generation=0,timer
  function row(d){
    return '<tr><td><b title="'+esc(d.title)+'">'+esc(d.title||d.group||'商品名未记录')+'</b>'+
      '<small>草稿 ID　'+esc(d.draftId||'未记录')+'</small></td>'+
      '<td>'+esc(d.code||'未记录')+'</td>'+
      '<td>'+esc(d.origin)+'<small>'+esc(d.operator||'操作人未记录')+'</small></td>'+
      '<td>'+esc(d.time||'时间未记录')+'<small>'+esc(d.timeSource||'')+'</small></td>'+
      '<td>'+verdict(d)+'<small>'+esc(d.hasQuery?'已存回读':'缺少回读')+' · '+esc(d.imageCount||0)+' 张图</small></td>'+
      '<td><button class="link" data-detail="'+esc(d.id)+'">查看详情</button></td></tr>'
  }
  async function load(next=1){
    clearTimeout(timer)
    if(!list.isConnected)return
    if(!root.isConnected)return
    const request=++generation,term=query.value.trim()
    summary.textContent='正在读取记录…'
    list.replaceChildren()
    try{
      const data=await api('draft-ledger',{storeId:shop.storeId,term,source:source.value,page:next,...(status.value?{status:status.value}:{})})
      if(request!==generation||!list.isConnected)return
      if(data.rows.some(d=>d.storeId!==shop.storeId))throw Error('店铺与记录不一致，请刷新后重试。')
      page=data.page
      const pages=Math.max(1,Math.ceil(data.total/data.pageSize))
      summary.textContent='共 '+data.total+' 条记录'
      if(!data.rows.length){
        list.innerHTML=term||source.value||status.value?empty('未找到匹配的草稿','请更换关键词或调整筛选条件。','folder-search'):
          empty('该店铺暂无上架记录','向这家店铺投递草稿后，记录会显示在这里。','history')
        return
      }
      list.innerHTML='<table><thead><tr><th>商品 / 草稿 ID</th><th>商品标识</th><th>来源 / 操作人</th><th>记录时间（北京）</th><th>核验与归档</th><th>操作</th></tr></thead><tbody>'+
        data.rows.map(row).join('')+'</tbody></table><div class="pager">共 '+esc(data.total)+' 条<span class="push"></span>'+
        '<button class="square" data-step="-1" aria-label="上一页" '+(page<=1?'disabled':'')+'>'+icon('chevron-left')+'</button>'+esc(page)+' / '+pages+
        '<button class="square" data-step="1" aria-label="下一页" '+(page>=pages?'disabled':'')+'>'+icon('chevron-right')+'</button></div>'
    }catch(e){
      if(request!==generation||!list.isConnected)return
      summary.textContent='读取失败'
      list.innerHTML=empty('无法读取草稿上架明细',esc(e.message),'cloud-off')
    }
  }
  query.oninput=()=>{
    generation++
    clearTimeout(timer)
    timer=setTimeout(()=>load(),250)
  }
  query.onkeydown=e=>{if(e.key==='Enter')load()}
  source.onchange=status.onchange=()=>load()
  $('[data-refresh]').onclick=()=>load(page)
  list.onclick=async e=>{
    const b=e.target.closest('button')
    if(!b)return
    if(b.dataset.step){
      load(page+Number(b.dataset.step))
      $('.draftLedger').scrollIntoView({block:'start'})
      return
    }
    if(!b.dataset.detail)return
    dialog('草稿上架明细','<div class="ledgerDetail">正在读取草稿档案…</div>',null,null,true)
    dlg.classList.add('ledgerDialog')
    const box=dlg.querySelector('.ledgerDetail')
    try{
      const record=await api('draft-ledger',{id:b.dataset.detail})
      if(record.storeId!==shop.storeId)throw Error('店铺与草稿不一致，请刷新后重试。')
      if(box.isConnected&&dlg.open)showRecord(box,record,esc,icon)
    }catch(error){box.textContent=error.message}
  }
  load()
}

function showRecord(box,d,esc,icon){
  const value=v=>missing(v)?'<small>未记录</small>':esc(typeof v==='object'?jsonText(v):v)
  const fields=entries=>'<dl>'+entries.map(([name,v])=>'<div><dt>'+esc(name)+'</dt><dd>'+
    value(sensitive(name)?'已隐藏':v)+'</dd></div>').join('')+'</dl>'
  const json=(label,data)=>missing(data)?'<p class="ledgerMissing">'+esc(label)+'未记录</p>':
    '<details><summary>'+esc(label)+'</summary><button class="link" type="button" data-copy>'+icon('copy',15)+'复制 JSON</button>'+
    '<pre tabindex="0">'+esc(jsonText(data))+'</pre></details>'
  const events=(d.events||[]).map(event=>'<section class="ledgerEvent"><b>'+esc(event.kind)+'</b>'+
    '<small>'+esc(event.time||'时间未记录')+(event.httpStatus?'　HTTP '+esc(event.httpStatus):'')+'</small>'+
    json('提交内容',event.request)+json('平台回执',event.response)+'</section>').join('')
  // 归档图片只能取本条记录的受控地址。报文中的平台图片链接仅显示为文本。
  const images=(d.images||[]).filter(image=>{
    const match=/^\/draft-ledger-image\?id=(\d+)&index=\d+$/.exec(image.url)
    return match&&match[1]===d.id
  })
  const thumbnails=images.map((image,i)=>'<button type="button" data-photo="'+i+'" title="'+esc(image.name)+'">'+
    '<img loading="lazy" src="'+esc(image.url)+'" alt="'+esc(image.name)+'"><span>'+esc(image.role||image.name)+'</span></button>').join('')
  const notes=[...(d.notes||[])]
  if(historical(d))notes.unshift('历史补录仅展示当时留存的资料，缺失项无法从当前商品推断。')
  if(d.verified===false)notes.unshift('本次投递尚未核验，请先核对店铺草稿箱，避免重复投递。')
  const business=Object.entries(d.fields||{})
  box.innerHTML='<div class="ledgerHead"><h2>'+esc(d.title||d.group||'商品名未记录')+'</h2>'+verdict(d)+'</div>'+
    fields([['店铺',d.storeName],['店铺 ID',d.storeId],['草稿 ID',d.draftId],['来源',d.origin],
      [historical(d)?'记录时间（北京）':'投递时间（北京）',d.time],['核验时间（北京）',d.verifiedTime],['时间来源',d.timeSource],['操作人',d.operator],
      ['商品标识',d.code],['商品独立编码',d.listingCode],['图片组',d.group],['中台商品版本',d.revision]])+
    (notes.length?'<ul class="ledgerNotes">'+notes.map(n=>'<li>'+esc(n)+'</li>').join('')+'</ul>':'')+
    '<h3>归档原图</h3>'+(thumbnails?'<div class="ledgerGallery">'+thumbnails+'</div>':'<p class="ledgerMissing">没有可预览的归档原图</p>')+
    '<h3>归档商品资料</h3><p class="ledgerMissing">库存和商品描述未随草稿提交，以下按归档值显示。</p>'+
    (business.length?fields(business):'<p class="ledgerMissing">商品字段未记录</p>')+
    '<h3>投递与核验记录</h3>'+json('中台原始快照',d.product)+(events||'<p class="ledgerMissing">提交内容和平台回执未记录</p>')+
    json('核验依据',d.verification)
  for(const photo of box.querySelectorAll('[data-photo]')){
    photo.querySelector('img').onerror=()=>{
      photo.disabled=true
      photo.querySelector('span').textContent='原图不可用'
    }
  }
  box.onclick=async e=>{
    const b=e.target.closest('button')
    if(!b)return
    if(b.dataset.photo!=null)return preview(images,Number(b.dataset.photo),icon)
    if(!b.hasAttribute('data-copy'))return
    const pre=b.nextElementSibling
    try{
      await navigator.clipboard.writeText(pre.textContent)
      b.textContent='已复制'
    }catch{
      const range=document.createRange()
      range.selectNodeContents(pre)
      const selection=window.getSelection()
      selection.removeAllRanges()
      selection.addRange(range)
      b.textContent='已选中，请手动复制'
    }
    setTimeout(()=>{b.innerHTML=icon('copy',15)+'复制 JSON'},2200)
  }
}

function preview(images,index,icon){
  const modal=document.createElement('dialog')
  modal.className='ledgerPreview'
  modal.setAttribute('aria-label','归档原图预览')
  modal.innerHTML='<header><b></b><button type="button" class="plain square" aria-label="关闭预览">'+icon('x')+'</button></header>'+
    '<img alt=""><footer><button type="button" data-step="-1" aria-label="上一张">'+icon('chevron-left')+'</button>'+
    '<span></span><button type="button" data-step="1" aria-label="下一张">'+icon('chevron-right')+'</button></footer>'
  const image=modal.querySelector('img')
  image.onerror=()=>{image.alt='原图读取失败，请关闭预览并重新打开详情。'}
  function draw(step){
    index=Math.max(0,Math.min(index+step,images.length-1))
    const current=images[index]
    modal.querySelector('b').textContent=current.name
    modal.querySelector('span').textContent=(index+1)+' / '+images.length
    modal.querySelector('[data-step="-1"]').disabled=index===0
    modal.querySelector('[data-step="1"]').disabled=index===images.length-1
    image.alt=current.role||'归档原图'
    image.src=current.url
  }
  modal.onclick=e=>{
    const b=e.target.closest('button')
    if(b)b.dataset.step?draw(Number(b.dataset.step)):modal.close()
  }
  modal.onkeydown=e=>{
    if(e.key==='ArrowLeft')draw(-1)
    if(e.key==='ArrowRight')draw(1)
  }
  modal.onclose=()=>modal.remove()
  document.body.append(modal)
  draw(0)
  modal.showModal()
}
