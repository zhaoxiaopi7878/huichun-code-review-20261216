const reasons={
  expired:'登录失效',denied:'访问受限',changed:'授权有变',unbound:'尚未绑定',local_error:'授权记录异常',
  limited:'平台限流，请稍后重试',network:'连接失败，请重试',incomplete:'清单不完整，请重新获取',
  unavailable:'获取失败，请重试',unread:'未获取',ok:'已获取'
}
const time=new Intl.DateTimeFormat('sv-SE',{dateStyle:'short',timeStyle:'short',timeZone:'Asia/Shanghai'})
const date=ms=>ms&&ms<8640000000000000?time.format(ms):'—'
const storeName=s=>s.name||s.id
const perPage=20
const request=s=>({storeId:s.id,updated:s.updated})

export function showStoreDrafts({root,api,icon,esc,empty,dialog,dlg}){
  const $=selector=>root.querySelector(selector)
  let stores=[],rows=[],page=1,pending=null,error='',status='',expanded=false
  const progress=new Map(),errors=new Map()
  root.innerHTML='<section class="panel remoteDrafts">'+
    '<div class="tools"><div class="select">'+icon('store',16)+'<select id="draftStore" aria-label="选择店铺"></select>'+icon('chevron-down',14)+'</div>'+
    '<div class="field">'+icon('search',17)+'<input id="draftQuery" type="search" aria-label="搜索平台草稿" placeholder="搜索商品、类目、店铺或草稿 ID"></div>'+
    '<div class="push"></div><button class="square" data-reload aria-label="刷新中台记录" title="刷新中台记录">'+icon('refresh-cw',16)+'</button>'+
    '<button class="primary" data-fetch>'+icon('download',17)+'获取草稿商品</button></div>'+
    '<div class="draftFeedback" role="status"></div><div class="draftOverview"></div><div class="draftRows"></div></section>'
  const filter=$('#draftStore'),query=$('#draftQuery'),fetchButton=$('[data-fetch]')
  const scope=()=>stores.filter(s=>!filter.value||s.id===filter.value)
  const available=()=>scope().filter(s=>!s.blocked)
  const busy=()=>!!pending
  function controls(){
    filter.disabled=busy()||!stores.length
    $('[data-reload]').disabled=busy()
    fetchButton.disabled=busy()?!progress.size:!available().length
    fetchButton.innerHTML=progress.size?'停止获取':icon('download',17)+'获取草稿商品'
    fetchButton.title=progress.size?'停止获取':filter.value?'获取当前店铺的全部草稿':'获取所有可用店铺的草稿'
  }
  function feedback(){
    const node=$('.draftFeedback')
    node.classList.toggle('bad',!!error)
    node.textContent=error||status
  }
  function shopRow(s){
    const message=progress.get(s.id)||errors.get(s.id)||(s.blocked?reasons[s.health]+'，请重新检测授权':reasons[s.state])
    const count=s.readAt?s.products.length+' 件':'—'
    const warn=errors.has(s.id)||s.blocked||!['ok','unread'].includes(s.state)
    return '<div class="draftShop"><button class="link" data-shop="'+s.id+'" title="筛选 '+esc(storeName(s))+'">'+esc(storeName(s))+'</button>'+
      '<span>'+count+'</span><small>最近获取　'+date(s.readAt)+'</small><span class="'+(warn?'bad':s.state==='ok'?'green':'')+'">'+esc(message||'未获取')+'</span>'+
      '<button data-one="'+s.id+'" class="link" '+(busy()||s.blocked?'disabled':'')+'>'+icon('download',14)+'获取</button></div>'
  }
  function overview(){
    const chosen=scope(),read=chosen.filter(s=>s.readAt)
    const blocked=chosen.filter(s=>s.blocked).length
    const count=read.reduce((sum,s)=>sum+s.products.length,0)
    const failed=chosen.some(s=>errors.has(s.id)||(!s.blocked&&!['unread','ok'].includes(s.state)))
    const note=failed&&read.length?'获取失败的店铺保留上次记录':blocked?'有 '+blocked+' 家店铺需检测授权':
      chosen.length===1&&read.length?'最近获取 '+date(read[0].readAt):'只读获取，不影响本地草稿'
    const scrollTop=$('.draftShops')?.scrollTop
    $('.draftOverview').innerHTML=stores.length?'<div class="draftSummary">'+
      '<span>已获取 <b>'+read.length+' / '+chosen.length+'</b> 家店铺'+(read.length?' · <b>'+count+'</b> 件草稿':'')+'</span><small>'+note+'</small>'+
      '<span class="push"></span><button class="link" data-expand aria-expanded="'+expanded+'">店铺记录'+icon('chevron-down',15)+'</button></div>'+
      (expanded?'<div class="draftShops">'+chosen.map(shopRow).join('')+'</div>':'')+
      (blocked?'<div class="draftWarning">'+icon('circle-alert',15)+'请在「店铺授权检测」复查不可用的店铺。<button class="link" data-act="nav" data-id="6">去检测</button></div>':''):''
    if(scrollTop&&expanded&&stores.length)$('.draftShops').scrollTop=scrollTop
  }
  function table(){
    const term=query.value.trim().toLowerCase()
    const chosen=scope()
    const list=chosen.flatMap(s=>s.products.map(d=>({s,d}))).filter(({s,d})=>
      !term||[s.name,s.id,d.name,d.id,d.path,d.category,d.cid].some(v=>v?.toLowerCase().includes(term)))
    list.sort((a,b)=>(b.d.updatedAt||0)-(a.d.updatedAt||0))
    const pages=Math.max(1,Math.ceil(list.length/perPage))
    page=Math.min(page,pages)
    rows=list.slice((page-1)*perPage,page*perPage)
    let html=''
    if(rows.length){
      html='<table><thead><tr><th>草稿商品</th><th>所属店铺</th><th>商品类目</th><th>平台更新时间</th><th>操作</th></tr></thead><tbody>'+
        rows.map(({s,d},i)=>'<tr><td><b>'+esc(d.name||'未命名草稿')+'</b><small>草稿 ID　'+esc(d.id)+'</small></td>'+
          '<td>'+esc(storeName(s))+'<small>店铺 ID　'+esc(s.id)+'</small></td>'+
          '<td title="'+esc(d.path)+'">'+esc(d.category||d.path||'未选类目')+'</td><td>'+date(d.updatedAt)+'</td>'+
          '<td><button class="link" data-detail-index="'+i+'" '+(busy()||s.blocked?'disabled':'')+'>查看详情</button></td></tr>').join('')+
        '</tbody></table><div class="pager">共 '+list.length+' 件<span class="push"></span>'+
        '<button class="square" data-step="-1" aria-label="上一页" '+(page===1?'disabled':'')+'>'+icon('chevron-left')+'</button>'+page+' / '+pages+
        '<button class="square" data-step="1" aria-label="下一页" '+(page===pages?'disabled':'')+'>'+icon('chevron-right')+'</button></div>'
    }else if(busy())html=empty(progress.size?'正在获取平台草稿':'正在加载店铺','', 'loader-circle')
    else if(!stores.length)html=error?'':empty('尚未绑定店铺','在主机完成店铺授权后，点击刷新中台记录。','store')
    else if(term)html=empty('未找到匹配的草稿','请更换关键词或切换店铺。','folder-search')
    else if(!chosen.some(s=>s.readAt))html=empty('尚未获取平台草稿',available().length?'选择店铺后点击「获取草稿商品」，可一次获取全部可用店铺。':'请先检查店铺授权。','download')
    else html=empty('未发现草稿商品','已成功获取的店铺中暂无草稿。','inbox')
    $('.draftRows').innerHTML=html
  }
  function draw(){
    controls()
    feedback()
    overview()
    table()
  }
  function select(id){
    filter.value=id
    page=1
    draw()
  }
  function updateStores(list){
    const id=filter.value
    stores=list
    filter.innerHTML='<option value="">全部店铺（'+stores.length+'）</option>'+stores.map(s=>
      '<option value="'+s.id+'">'+esc(storeName(s))+' · '+s.id+(s.blocked?'（授权不可用）':'')+'</option>').join('')
    if(stores.some(s=>s.id===id))filter.value=id
  }
  async function refresh(){
    if(busy())return
    pending=new AbortController()
    status='正在加载店铺…'
    error=''
    draw()
    try{
      const result=await api('store-drafts',{},false,null,pending.signal)
      updateStores(result.stores)
      errors.clear()
      expanded=!stores.some(s=>s.readAt)||stores.some(s=>!['ok','unread'].includes(s.state))
    }catch(e){error=e.message||'无法读取店铺清单，请刷新重试。'}
    finally{pending=null;status='';if(root.isConnected)draw()}
  }
  async function read(id){
    if(busy())return
    const targets=(id?stores.filter(s=>s.id===id&&!s.blocked):available()).map(request)
    if(!targets.length)return
    pending=new AbortController()
    let done=0,failed=0
    for(const t of targets){
      progress.set(t.storeId,'等待获取')
      errors.delete(t.storeId)
    }
    const waiting=()=>status='正在获取草稿商品，已完成 '+done+' / '+targets.length+' 家'
    waiting()
    error=''
    expanded=true
    page=1
    draw()
    try{
      const result=await api('store-drafts',{targets},false,event=>{
        if(!root.isConnected||pending.signal.aborted)return
        const key=event.store?.id||event.storeId
        const p=event.progress
        if(p){
          progress.set(key,({identity:'核验授权',verify:'核对归属',restart:'重新获取',saving:'保存清单'})[p.stage]||
            '第 '+p.page+' 页 · 已获取 '+p.done+(p.total==null?'':' / '+p.total)+' 件')
          overview()
          return
        }
        if(!progress.delete(key))return
        done++
        if(event.store)stores=stores.map(s=>s.id===key?event.store:s)
        if(event.error)errors.set(key,event.error)
        if(event.error||event.store?.state!=='ok')failed++
        waiting()
        feedback()
        overview()
        table()
      },pending.signal)
      status='获取完成，成功 '+(done-failed)+' 家'+(failed?'，失败 '+failed+' 家':'')
      if(result.limited)error='平台暂时限流，已停止后续获取。请稍后重试。'
      else if(done!==targets.length)error='部分店铺未返回结果，请刷新记录后重试。'
      expanded=!!error||!!failed
    }catch(e){
      status=pending.signal.aborted?'已停止获取，已完成的店铺记录已保留。':''
      if(!pending.signal.aborted)error=e.message||'获取失败，请稍后重试。'
    }finally{
      pending=null
      progress.clear()
      if(root.isConnected)draw()
    }
  }
  async function open({s,d}){
    if(busy()||s.blocked)return
    const control=new AbortController()
    dialog('平台草稿详情','<div class="draftDetail" role="status">正在获取草稿详情…</div>',null,null,true)
    const box=dlg.querySelector('.draftDetail')
    const close=()=>control.abort()
    dlg.addEventListener('close',close,{once:true})
    try{
      const {state,detail}=await api('store-drafts',{...request(s),draftId:d.id},false,null,control.signal)
      if(!box.isConnected)return
      if(state!=='ok')throw Error(reasons[state]||'草稿可能已变更，请重新获取。')
      const photoGroup=(title,urls)=>!urls.length?'':'<h3>'+title+'（'+urls.length+'）</h3><div class="gallery">'+
        urls.map((url,i)=>'<a href="'+esc(url)+'" target="_blank" rel="noopener noreferrer"><img referrerpolicy="no-referrer" loading="lazy" alt="'+title+(i+1)+'" src="'+esc(url)+'"></a>').join('')+'</div>'
      box.innerHTML='<h2>'+esc(detail.name||d.name||'未命名草稿')+'</h2><small>'+esc(storeName(s))+'　·　草稿 ID '+esc(d.id)+'</small>'+
        '<p>'+esc(detail.path||d.path||d.category||'未选类目')+'</p>'+photoGroup('商品图片',detail.images)+
        '<h3>商品属性</h3>'+(detail.attributes.length?'<dl>'+detail.attributes.map(a=>'<div><dt>'+esc(a.name)+'</dt><dd>'+esc(a.value||'—')+'</dd></div>').join('')+'</dl>':'<small>暂无属性</small>')+
        '<h3>商品规格</h3>'+(detail.skus.length?'<div class="scroll"><table><thead><tr><th>SKU 货号</th><th>规格</th><th>供货价</th></tr></thead><tbody>'+
        detail.skus.map(k=>'<tr><td>'+esc(k.code||'—')+'</td><td>'+esc(k.spec||'—')+'</td><td>'+(k.price==null?'—':(k.price/100).toFixed(2)+' '+esc(k.currency))+'</td></tr>').join('')+
        '</tbody></table></div>':'<small>暂无规格</small>')+photoGroup('详情图',detail.detailImages)+photoGroup('外包装图',detail.packageImages)
    }catch(e){if(box.isConnected)box.textContent=e.message||'获取失败，请重试。'}
    finally{dlg.removeEventListener('close',close)}
  }
  filter.onchange=()=>select(filter.value)
  query.oninput=()=>{page=1;table()}
  root.onclick=e=>{
    const b=e.target.closest('button')
    if(!b||b.disabled)return
    const data=b.dataset
    if('fetch' in data)return busy()?pending.abort():read()
    if('reload' in data)return refresh()
    if('expand' in data){expanded=!expanded;overview();$('[data-expand]').focus({preventScroll:true})}
    if(data.one)return read(data.one)
    if(data.shop&&!busy())select(data.shop)
    if(data.detailIndex!=null)return open(rows[Number(data.detailIndex)])
    if(data.step){page+=Number(data.step);table();$('.remoteDrafts').scrollIntoView({block:'start'})}
  }
  const watch=new MutationObserver(()=>{
    if(!root.isConnected){pending?.abort();watch.disconnect()}
  })
  watch.observe(document.getElementById('app'),{childList:true,subtree:true})
  refresh()
}
