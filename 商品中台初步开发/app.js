import {openEditor} from './editor.mjs'
const $=s=>document.querySelector(s)
const all=s=>[...document.querySelectorAll(s)]
const root=$('#app'), dlg=$('#dialog'), toast=$('#toast')
const esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const icon=(name,size=18)=>'<svg width="'+size+'" height="'+size+'" class="icon" aria-hidden="true"><use href="/assets/icons.svg#i-'+name+'"/></svg>'
const btn=(action,label,glyph,cls='',id='')=>'<button type="button" class="'+cls+'" data-act="'+action+'" data-id="'+id+'" title="'+label+'" aria-label="'+label+'">'+(glyph?icon(glyph):'')+(cls.includes('square')?'':label)+'</button>'
const brand='<div class="brand"><img alt="" src="/assets/logo.svg"><b>汇纯</b><span>商品中台</span></div>'
const tabs=['预上架商品','店铺草稿箱','历史导入','用户管理','图片目录','新建商品','店铺授权检测','已上架商品','店铺商品监控']
const codes=['package','store','history','users','folder-open','plus','shield-check','check-check','monitor']
const date=n=>new Date(n).toLocaleString('sv-SE').slice(0,16)
const ref=p=>({id:p.id,rev:p.rev})
const item=id=>state.items.find(p=>p.id===id)
const platformDrafts=9,draftLedger=10
const pageHashes={8:'#product-monitor',[platformDrafts]:'#store-drafts',[draftLedger]:'#draft-ledger'}
const ledgerPath=()=>location.hash.match(/^#draft-ledger(?:\/([1-9]\d{0,63}))?$/)
let ledgerRoute
let state,page=5,batch=0,number=1,perPage=15,timer,editor,queue,detailDialog
const selected=new Set()
let selection,previousShops=[]
function leave(){
  if(editor?.saving)return false
  return !editor?.dirty||confirm('当前商品还没有保存，确定放弃修改吗？')
}
function go(index,hash=pageHashes[index]||''){
  if(!leave())return
  if(hash||ledgerPath()||Object.values(pageHashes).includes(location.hash)){
    history.replaceState(null,'',location.pathname+location.search+hash)
  }
  page=index;batch=0;number=1;selected.clear();shell()
}

function notify(msg){
  toast.textContent=msg
  toast.hidden=false
  clearTimeout(timer)
  timer=setTimeout(()=>toast.hidden=true,3500)
}
async function readProgress(response,onProgress,multi){
  const reader=response.body.pipeThrough(new TextDecoderStream()).getReader()
  let tail=''
  try{
    while(true){
      const {done,value}=await reader.read()
      if(done)throw Error('读取进度连接已断开，请刷新本地记录核对结果。')
      const lines=value.split('\n')
      lines[0]=tail+lines[0]
      tail=lines.pop()
      for(const line of lines){
        if(!line.trim())continue
        const event=JSON.parse(line)
        if(multi){
          if(event.complete)return event
          if(event.store||event.storeId){onProgress(event);continue}
        }
        if(event.error)throw Error(event.error)
        if(event.progress)onProgress(event.progress)
        else if(event.store)return event
      }
    }
  }finally{reader.releaseLock()}
}
async function api(path,data={},raw=false,onProgress,signal){
  const config=raw?{body:data}:{body:JSON.stringify(data),headers:{'Content-Type':'application/json'}}
  if(path==='assign'&&new Blob([config.body]).size>2*1048576)throw Error('本次商品数量超过单次保存上限，请在左侧分批勾选商品。未勾选的商品会保留到下一批。')
  if(onProgress)config.headers.Accept='application/x-ndjson'
  const r=await fetch('/'+path,{method:'POST',...config,signal})
  if(r.status===403){dlg.close();detailDialog?.close();await load();throw Error('请重新登录管理员账号')}
  if(onProgress&&r.headers.get('content-type')?.includes('application/x-ndjson'))return readProgress(r,onProgress,Array.isArray(data.targets))
  const v=await r.json()
  if(!r.ok)throw Error(v.error)
  return v
}
function credentials(newUser){
  return '<label>账号<div class="field">'+icon('user-round')+'<input name="account" placeholder="请输入账号" required maxlength="40" autocomplete="username"></div></label>'+
  '<label>密码<div class="field">'+icon('lock-keyhole')+'<input name="pwd" placeholder="'+(newUser?'请设置至少 8 位密码':'请输入密码')+'" type="password" required minlength="8" maxlength="128" autocomplete="'+(newUser?'new-password':'current-password')+'">'+btn('eye','显示密码','eye','square plain')+'</div></label>'
}
function bind(form,fn){
  form.onsubmit=async e=>{
    e.preventDefault()
    const out=form.querySelector('output'),submit=form.querySelector('[type=submit]')
    out.textContent=''
    submit.disabled=true
    try{await fn(form)}
    catch(error){out.textContent=error.message}
    finally{submit.disabled=false}
  }
}
function auth(){
  const {user,ready}=state
  const title=ready?'登录商品中台':'创建管理员账号'
  root.innerHTML='<main class="auth"><section class="intro">'+brand+
    '<div class="art"><img src="/assets/studio.svg" alt=""><h2>一次建档，多店分配</h2><p>扫描商品图片，匹配原品，管理店铺草稿</p></div></section>'+
    '<section class="authRight"><div class="authBox">'+brand+(user?
    '<h1>'+esc(user.name)+'</h1><p>普通用户权限暂未开放，请联系管理员。</p>'+btn('logout','退出登录','log-out'):
    '<h1>'+title+'</h1><p>'+(ready?'欢迎回来，请使用你的账号登录':'首次使用，请先设置本机管理员账号')+'</p><form>'+credentials(!ready)+'<output></output><button class="primary" type="submit">'+(ready?'登录':'创建并进入中台')+icon('arrow-right')+'</button></form>')+
    '</div><small>'+icon('shield-check',16)+' '+(location.hostname==='127.0.0.1'?'本机工作区 · 数据保存在此电脑':'局域网工作区 · 数据保存在中台主机')+'</small></section></main>'
  if(!user)bind($('form'),async f=>{
    await api(ready?'login':'setup',{name:f.account.value.trim(),password:f.pwd.value})
    await load()
  })
}
function dialog(title,content,submit,action,wide=false){
  dlg.className=wide?'wide':''
  dlg.innerHTML='<form><header><h2>'+esc(title)+'</h2>'+btn('close','关闭','x','square plain')+'</header><div class="dialogBody">'+content+'</div><output></output>'+
    (submit?'<footer>'+btn('close','取消')+'<button type="submit" class="'+(submit==='确认删除'?'red':'primary')+'">'+submit+'</button></footer>':'')+'</form>'
  dlg.showModal()
  if(submit)bind(dlg.querySelector('form'),async f=>{await action(f);dlg.close()})
}
dlg.addEventListener('close',()=>dlg.replaceChildren())
function help(){
  dialog('新建商品说明','<div class="guide"><h3>读取文件夹图片组</h3><p>点击「读取文件夹图片组」后，中台会自动保存当前目录的清单和缩略图。再次进入本页时显示上次结果。文件夹有变动时，再次点击按钮更新清单。读取失败会保留上次结果。</p>'+
    '<h3>图片组名称</h3><p>按「原品码_中文名_序号_品牌名」识别文件夹。序号和品牌都可省略。末段为纯英文字母时识别为品牌，例如「YP-QJSJ-LAN_羽绒服_JADI」的品牌是 JADI。已有的商品品牌优先。</p>'+
    '<h3>品牌</h3><p>无品牌时，清单用黄色显示「并无明确品牌」。点击「查看详情」，在「基本信息」的品牌框中填写或修改，和其他资料一起保存。手填品牌优先于原品库和文件夹名称。</p>'+
    '<h3>原品匹配</h3><p>用第一个下划线前的原品码精确匹配。多个文件夹共用一个原品码时，会读取同一份原品资料，中文名不参与匹配。原品库尚未接入、查无记录、库内编码重复或类目待核对时，可在详情中手动填写。</p>'+
    '<h3>主营品类</h3><p>读取图片组时，优先按文件夹名中的 CJ 场景编号匹配主营品类。没有编号时，取匹配到的最长场景名称。同名对应多个品类时显示「待核对」。选择「品类未确定」可集中查看这些图片组，仍可加入预上架。主营品类与 Temu 商品类目分别匹配。</p>'+
    '<h3>图片和保存</h3><p>支持 JPG、JPEG、PNG、WebP。每组最多 200 张，单张不超过 32 MB，整组小于 160 MB。展开「文件夹未加入」可查看原因。点击缩略图查看大图，勾选后可加入预上架。这两项操作需要能访问原图。已加入的图片组可直接查看详情并编辑。</p>'+
    '<h3>商品类目</h3><p>点击「更新平台模板」可从 Temu 逐级更新当前路径的可选类目。更新后显示平台类目，保留已选类目和已填属性。更新失败时可继续使用原列表。</p>'+
    '<h3>商品属性</h3><p>选择末级类目后显示 Temu 模板的必填项和选填项。部分属性在选择上级属性后显示。品牌名与基本信息同步。点击「更新平台模板」单独更新当前类目的属性。更新结果显示在模块标题下方。</p>'+
    '<h3>物流与合规</h3><p>选择「敏感品」后可勾选多种敏感属性，按提示填写对应数值。切换为「非敏感品」并保存后会清除原敏感属性。合规协议由中台统一填写。长宽高按毫米填写，体积自动换算为立方厘米。</p>'+
    '<h3>批量分配店铺</h3><p>在预上架商品列表勾选商品，按住 Shift 可连续多选。搜索和翻页保留勾选，点「全选筛选结果」可一次选中所有匹配页。点「批量分配店铺」，复核本次商品并勾选一家或多家店铺。未勾选的商品留给下一批，保存时保留原有店铺，跳过重复分配。</p>'+
    '<h3>查看上架记录</h3><p>加入预上架和分配店铺仅在本地保存。运行上架脚本并核验成功后，可在「已上架商品」查看独立编码、店铺和时间。</p></div>')
}
function shell(){
  queue=editor=null
  ledgerRoute=null
  selection=null
  const section=page===platformDrafts?1:page===draftLedger?7:page
  const nav=t=>[t===5?'<small>商品管理</small>':t===3?'<small>系统设置</small>':'',btn('nav',tabs[t],codes[t],section===t?'active':'',t)].join('')
  const name=esc(state.user.name),heading=tabs[section]
  const menu=state.monitorOnly?[8]:[5,0,1,7,8,2,3,4,6].filter(i=>(i!==7||state.imageGroups)&&(i!==2||state.batches.length)&&(i!==6||state.storeHealth)&&(i!==8||state.productMonitor))
  root.innerHTML='<div class="workspace"><div class="shade" data-act="menu"></div><aside>'+brand+
    '<nav>'+menu.map(nav).join('')+'</nav><div class="profile"><span class="avatar">'+esc(state.user.name.slice(0,1).toUpperCase())+'</span><div><b>'+name+'</b><small>管理员</small></div>'+btn('logout','退出登录','log-out','square plain')+'</div></aside>'+
    '<div class="main"><header class="bar">'+btn('menu','切换侧栏','panel-left','square plain')+'<span class="crumb">'+([3,4,6].includes(page)?'系统设置':'商品管理')+icon('chevron-right',14)+'</span><b>'+heading+'</b><span class="push"></span><span class="local"><i></i>'+(location.hostname==='127.0.0.1'?'本机工作区':'局域网工作区')+'</span>'+btn('help','新建商品说明','circle-help','square plain')+'</header>'+
    '<main class="content"><div class="title"><h1>'+heading+'</h1>'+(page===0?btn('nav','新建商品','plus','primary',5):page===3?btn('addUser','新增用户','plus','primary'):'')+'</div><div id="body"></div></main></div></div>'
  if((section===1&&state.storeDrafts)||(section===7&&state.draftLedger)){
    const choices=section===1?[[1,'本地草稿'],[platformDrafts,'Temu 平台草稿']]:[[7,'商品汇总'],[draftLedger,'草稿上架明细']]
    $('.title').insertAdjacentHTML('afterend','<div class="draftTabs" role="group" aria-label="'+(section===1?'草稿来源':'上架记录视图')+'">'+
      choices.map(([id,label])=>
        '<button type="button" data-act="nav" data-id="'+id+'" aria-pressed="'+(page===id)+'">'+label+'</button>').join('')+'</div>')
  }
  if(page===draftLedger&&state.draftLedger){
    const target=$('#body')
    import('./draft-ledger-view.mjs').then(({showDraftLedger})=>{
      if(target.isConnected){
        ledgerRoute=showDraftLedger({root:target,api,icon,esc,empty,dialog,dlg})
        ledgerRoute(ledgerPath()?.[1])
      }
    }).catch(()=>{target.textContent='草稿上架明细加载失败，请刷新页面后再试。'})
  }
  else if(page===platformDrafts){
    const target=$('#body')
    import('./store-drafts-view.mjs').then(({showStoreDrafts})=>{
      if(target.isConnected)showStoreDrafts({root:target,api,icon,esc,empty,dialog,dlg})
    }).catch(()=>{target.textContent='平台草稿加载失败，请刷新页面后再试。'})
  }
  else if(page===7||page===5){
    const target=$('#body')
    if(page===5)$('.title').insertAdjacentHTML('beforeend',btn('manual','手动新建','pencil'))
    import('./groups-view.mjs').then(({showGroups,showListed})=>{
      if(!target.isConnected)return
      const view={root:target,api,icon,esc,notify,empty,dialog,dlg,details}
      if(page===7)return showListed(view)
      queue=editor=showGroups({...view,folder:state.folder,onFolder:path=>state.folder=path,
        edit:openSaved,onSaved:async()=>{state=await api('state')}})
    }).catch(()=>{target.textContent='商品页面加载失败，请刷新重试。'})
  }
  else if(page<2)products()
  else if(page===2)historyPage()
  else if(page===3)users()
  else if(page===8){
    const target=$('#body')
    if(!document.querySelector('link[href="/product-monitor.css"]')){
      const css=document.createElement('link')
      css.rel='stylesheet'
      css.href='/product-monitor.css'
      document.head.append(css)
    }
    import('./product-monitor-view.mjs').then(({showMonitor})=>{
      if(target.isConnected)showMonitor({root:target,api,icon,esc,empty,dialog,notify,canCheck:state.storeHealth})
    }).catch(()=>{target.textContent='商品监控加载失败，请刷新重试。'})
  }
  else if(page===6){
    const target=$('#body')
    import('./store-health-view.mjs').then(({showHealth})=>{
      if(target.isConnected)showHealth({root:target,api,icon,esc,empty,notify})
    }).catch(()=>{target.textContent='检测页加载失败，请刷新页面后再试。'})
  }
  else libraryPage()
}
async function load(){
  state=await api('state')
  if(state.user?.role!=='admin'){
    page=5;batch=0;editor=queue=null
    selection=null
    previousShops=[]
    selected.clear()
    return auth()
  }
  if(state.monitorOnly||(state.productMonitor&&location.hash==='#product-monitor'))page=8
  else if(state.storeDrafts&&location.hash==='#store-drafts')page=platformDrafts
  else if(state.draftLedger&&ledgerPath())page=draftLedger
  else if(page===draftLedger)page=state.imageGroups?7:5
  shell()
}
function historyPage(){
  $('#body').innerHTML='<div class="panel scroll"><table><thead><tr><th>原始入参表</th><th>图片文件夹</th><th>导入商品</th><th>导入时间</th><th>操作</th></tr></thead><tbody>'+
    state.batches.map(b=>'<tr><td><div class="inline green">'+icon('file-spreadsheet')+esc(b.filename)+'</div></td><td>'+esc(b.folder)+'</td><td>'+b.amount+' 件</td><td>'+date(b.date)+'</td><td><div class="inline">'+btn('batch','查看商品','','link',b.id)+'<a class="link" href="/original?id='+b.id+'" download>下载原表</a></div></td></tr>').join('')+
    '</tbody></table>'+(!state.batches.length?empty('暂无导入记录','成功导入的原始 Excel 会保存在这里。','history'):'')+'</div>'
}
function users(){
  $('#body').innerHTML='<div class="panel scroll"><table><thead><tr><th>账号</th><th>角色</th><th>权限范围</th></tr></thead><tbody>'+
    state.users.map(u=>'<tr><td><div class="inline"><span class="avatar">'+esc(u.name.slice(0,1).toUpperCase())+'</span>'+esc(u.name)+'</div></td><td>'+(u.role==='admin'?'管理员':'普通用户')+'</td><td>'+(u.role==='admin'?'全部功能':'暂时仅可登录')+'</td></tr>').join('')+'</tbody></table></div>'
}
function empty(title,hint,glyph='inbox'){
  return '<div class="empty"><span>'+icon(glyph,32)+'</span><b>'+title+'</b><small>'+hint+'</small></div>'
}
function libraryPage(){
  $('#body').innerHTML='<form class="panel library"><header><img alt="" src="/assets/folder.svg"><div><h2>商品图片根目录</h2><small>手动草稿脚本与中台共用此目录</small></div></header>'+
    '<label for="folderPath">目录地址</label><div class="pathLine"><input id="folderPath" name="path" autocomplete="off" required maxlength="1024" value="'+esc(state.folder)+'">'+btn('probe','测试读取','folder-search')+'</div>'+
    '<small>填写中台主机可读取的本地绝对路径或共享路径。选到商品子文件夹的上一级。</small>'+
    '<div id="pathStatus" role="status"></div><div class="note">'+icon('info')+
    '<div>修改根目录不会改变已经入库的商品。<br>下次手动运行草稿脚本时，上架入参表.xlsx、外包装图片.jpg 和归档目录也会随之切换。</div></div>'+
    '<footer>'+btn('restore','撤销修改')+'<button class="primary" type="submit">'+icon('check')+'保存目录</button></footer></form>'
  const input=$('#folderPath')
  input.oninput=()=>$('#pathStatus').replaceChildren()
  $('.library').onsubmit=e=>{e.preventDefault();checkLibrary(true)}
}
async function checkLibrary(save){
  const input=$('#folderPath'),form=input.form,output=$('#pathStatus')
  if(input.disabled||!form.reportValidity())return
  const path=input.value,current=state.folder
  for(const node of form.elements)node.disabled=true
  output.className=''
  output.textContent='正在检查中台主机读取权限…'
  try{
    const info=await api('library',{path,save,current})
    if(save){
      state.folder=info.path

      input.value=info.path
      notify('图片目录已保存')
    }
    output.className='green'
    output.textContent=(save?'已保存，':'')+'目录可读取。'+(info.package?'已找到固定外包装图。':'未找到外包装图片.jpg，仍可预上架，手动保存草稿前请补齐。')
  }catch(error){
    output.className='bad'
    output.textContent=error.message
  }finally{
    for(const node of form.elements)node.disabled=false
  }
}
function products(){
  const shops=new Set(state.shops)
  if(page)for(const p of state.items)for(const s of p.stores)shops.add(s)
  $('#body').innerHTML=(page?'<div class="note">'+icon('info')+'草稿仅保存在中台主机，尚未同步到 Temu。编辑商品会更新所有关联店铺。</div>':'')+
    '<section class="panel listing"><div class="tools"><h2>'+(page?'本地草稿':'商品列表')+'<span id="total"></span></h2><div class="push"></div>'+
    '<div class="field">'+icon('search',17)+'<input id="q" type="search" aria-label="搜索商品" placeholder="搜索类目、商品或编号"></div>'+
    '<div class="select">'+icon(page?'store':'list-filter',16)+'<select id="filter" aria-label="筛选商品">'+(page?'<option value="">全部店铺</option>'+[...shops].map(s=>'<option>'+esc(s)+'</option>').join(''):'<option value="">全部状态</option><option value="0">未分配</option><option value="1">已分配</option>')+'</select>'+icon('chevron-down',14)+'</div>'+btn('reload','刷新列表','refresh-cw','square')+'</div>'+
    '<div id="batchScope"></div><div id="bulk">'+
    '<span class="selectionCount" role="status"></span><button type="button" class="link" data-act="selectMatches"></button>'+
    btn('unselect','清空选择','','link')+'<span class="push"></span>'+btn('assign','批量分配店铺','store','primary')+
    '</div><div id="list"></div></section>'
  $('#q').oninput=$('#filter').onchange=()=>{number=1;list()}
  list()
}
function matchesProduct(p,term){
  return !term||[p.title,p.sku,p.code,p.group,p.originalCode,p.brand,p.draft?.path].some(s=>s?.toLowerCase().includes(term))
}
// 勾选时只同步当前页的状态，避免重建表格、重新请求缩略图或反复扫描全部商品。
function markProducts(rows,checked){
  for(const p of rows){
    if(selected.has(p.id)===checked)continue
    if(checked)selected.add(p.id)
    else selected.delete(p.id)
    selection.count+=checked?1:-1
  }
  syncSelection()
}
function syncSelection(){
  const {rows,found,count}=selection
  const outside=selected.size-count
  const bulk=$('#bulk'),allMatches=$('[data-act=selectMatches]')
  bulk.classList.toggle('hasSelection',!!selected.size)
  $('.selectionCount').innerHTML='已选 <b>'+selected.size+'</b> 件'+(outside?' <small>含筛选外 '+outside+' 件</small>':'')
  const range=$('#q').value.trim()||$('#filter').value||batch?'全选筛选结果':'选择全部商品'
  allMatches.textContent=(count===found.length&&count?'已全选':range)+'（'+found.length+'）'
  allMatches.disabled=count===found.length
  $('[data-act=unselect]').hidden=!selected.size
  $('#bulk [data-act=assign]').disabled=!selected.size
  const head=$('[data-select="0"]')
  let ticked=0
  for(const c of all('#list tbody [data-select]')){
    c.checked=selected.has(Number(c.dataset.select))
    if(c.checked)ticked++
    c.closest('tr').classList.toggle('chosen',c.checked)
  }
  head.disabled=!rows.length
  head.checked=!!rows.length&&ticked===rows.length
  head.indeterminate=ticked>0&&!head.checked
}
function list(){
  const term=$('#q').value.trim().toLowerCase(),filter=$('#filter').value
  if(!selection||selection.source!==state.items||selection.batch!==batch||selection.term!==term||selection.filter!==filter){
    const found=state.items.filter(p=>(!batch||batch===p.batch)&&matchesProduct(p,term)&&
      (page?(p.stores.length&&(!filter||p.stores.includes(filter))):(!filter||Boolean(p.stores.length)===Boolean(Number(filter)))))
    if(selected.size&&selection?.source!==state.items){
      const live=new Set(state.items.map(p=>p.id))
      for(const id of selected)if(!live.has(id))selected.delete(id)
    }
    selection={source:state.items,batch,term,filter,found,anchor:null,count:found.reduce((n,p)=>n+selected.has(p.id),0)}
  }
  const {found}=selection
  const pages=Math.max(1,Math.ceil(found.length/perPage))
  number=Math.min(number,pages)
  const start=(number-1)*perPage
  const rows=selection.rows=found.slice(start,start+perPage)
  $('#total').textContent=found.length
  $('#batchScope').innerHTML=batch?'<div class="note">仅查看批次 #'+batch+btn('all','显示全部','','link')+'</div>':''
  const checkbox=(id,label)=>'<input type="checkbox" data-select="'+id+'" aria-label="'+esc(label)+'" title="'+(id?'按住 Shift 连选一段商品':'选择本页')+'">'
  function row(p){
    const details=p.sourceFolder?[p.group,p.originalName].filter(Boolean).join(' · '):p.code||p.sku
    return '<tr><td>'+checkbox(p.id,'选择 '+p.title)+'</td><td><div class="product '+(p.sourceFolder?'savedGroup':'')+'">'+
      (p.photos?'<button class="thumb" data-act="photos" data-id="'+p.id+'" aria-label="查看'+esc(p.title)+'图片"><img src="/thumb?id='+p.id+'" loading="lazy" alt=""><span>'+p.photos+' 张</span></button>':'')+
      '<div><button class="productTitle" title="'+esc(p.title)+'" data-act="edit" data-id="'+p.id+'">'+esc(p.title)+'</button><small title="'+esc(details)+'">'+esc(details||p.code||'—')+'</small></div></div></td>'+
      '<td class="groupCell"><b title="'+esc(p.draft?.path)+'">'+esc(p.draft?.path||(p.sourceFolder?'待补充类目':'历史商品'))+'</b></td>'+
      '<td>'+(p.draft?p.draft.count+' 项':'—')+'</td><td>'+(p.stores.length?'<span class="badge success" title="'+esc(p.stores.join('、'))+'">'+(p.stores.length===1?esc(p.stores[0]):p.stores.length+' 家店铺')+'</span>':'<span class="badge">未分配</span>')+'</td>'+
      '<td class="actions"><div class="inline">'+btn('edit','查看详情','','link',p.id)+btn('assign','分配店铺','','link',p.id)+(!page?btn('delete','删除','trash-2','plain square danger',p.id):'')+'</div></td></tr>'
  }
  $('#list').innerHTML='<div class="scroll"><table><thead><tr><th>'+checkbox(0,'选择本页')+'</th><th>商品信息</th><th>商品类目</th><th>已填属性</th><th>分配店铺</th><th>操作</th></tr></thead><tbody>'+rows.map(row).join('')+'</tbody></table></div>'+
    (!rows.length?(term||filter||batch?empty('未找到商品','请更换关键词或筛选条件。','folder-search'):page?empty('暂无本地草稿','在预上架商品中分配店铺后，即可在此查看。','store'):empty('还没有预上架商品','点击「新建商品」选择类目并保存第一份草稿。','package-open')):
    '<div class="pager">共 '+found.length+' 件<select id="listSize" aria-label="每页商品数">'+[15,50,100].map(n=>'<option value="'+n+'" '+(perPage===n?'selected':'')+'>'+n+' 件/页</option>').join('')+'</select><span class="push"></span>'+btn('prev','上一页','chevron-left','square')+number+' / '+pages+btn('next','下一页','chevron-right','square')+'</div>')
  if(rows.length){
    $('[data-act=prev]').disabled=number===1
    $('[data-act=next]').disabled=number===pages
    $('#listSize').onchange=e=>{perPage=Number(e.target.value);turnPage(1)}
  }
  syncSelection()
  all('#list [data-select]').forEach((c,i)=>c.onclick=e=>{
    const index=start+i-1, anchor=selection.anchor
    if(!i)markProducts(rows,c.checked)
    else if(e.shiftKey&&anchor!=null)markProducts(found.slice(Math.min(index,anchor),Math.max(index,anchor)+1),c.checked)
    else markProducts([rows[i-1]],c.checked)
    selection.anchor=i?index:null
  })
}
function turnPage(n){
  number=n
  list()
  $('.listing').scrollIntoView({block:'start'})
}
async function refresh(){
  state=await api('state')
  if(state.user?.role!=='admin')return load()
  if(page<2)list()
  else shell()
}
function assign(id){
  if(!id)return bulkAssign()
  const p=item(id)
  dialog('分配店铺','<p>'+esc(p.title)+'</p><div class="shops">'+
    state.shops.map(s=>'<label><input type="checkbox" name="store" value="'+esc(s)+'" '+(p.stores.includes(s)?'checked':'')+'>'+icon('store')+esc(s)+'</label>').join('')+
    '</div><p class="note">'+icon('info',16)+'取消勾选会移除对应的本地草稿。仅保存本地草稿，不会提交至 Temu。</p>','保存分配',async f=>{
      const stores=new FormData(f).getAll('store')
      await api('assign',{items:[ref(p)],stores});await refresh();notify('店铺分配已保存')
    })
}
function bulkAssign(){
  const products=state.items.filter(p=>selected.has(p.id))
  if(!products.length)return
  const stores=[...new Set(state.shops)],targets=new Set(),included=new Set(),existing=new Map()
  const recent=previousShops.filter(s=>stores.includes(s))
  let matches=products,offset=0,shopMatches=stores
  const size=6
  const search=(id,label)=>'<div class="field">'+icon('search',16)+'<input type="search" id="'+id+'" placeholder="'+label+'" aria-label="'+label+'"></div>'
  dialog('批量分配店铺',
    '<div class="assignColumns"><section class="pickProducts"><h3>本次商品 <span id="pickedTotal"></span></h3>'+
    search('productSearch','搜索已选商品或编号')+
    '<div class="pickTools"><label><input type="checkbox" id="pickAll"><span></span></label><div class="push"></div>'+
    '<button type="button" class="link" id="pickPrev" aria-label="上一组商品">'+icon('chevron-left',15)+'</button><small id="pickPage"></small>'+
    '<button type="button" class="link" id="pickNext" aria-label="下一组商品">'+icon('chevron-right',15)+'</button></div>'+
    '<div id="pickRows"></div></section>'+
    '<section class="pickShops"><h3>目标店铺 <span id="targetTotal"></span></h3>'+
    search('shopSearch','搜索店铺名称')+
    '<div class="pickTools"><label><input type="checkbox" id="shopAll"><span></span></label><div class="push"></div>'+
    (recent.length?'<button type="button" class="link" id="reuseTargets" title="'+esc(recent.join('、'))+'">'+icon('history',15)+'沿用上次</button>':'')+
    '<button type="button" class="link" id="clearTargets">清空</button></div>'+
    '<div id="shopRows">'+stores.map(s=>'<label><input type="checkbox" name="store" value="'+esc(s)+'">'+icon('store',17)+'<b>'+esc(s)+'</b><small></small></label>').join('')+
    '<p hidden>没有匹配的店铺</p></div></section></div>',
    '保存分配',save,true)
  dlg.classList.add('assignDialog')
  const submit=dlg.querySelector('[type=submit]')
  dlg.querySelector('.dialogBody').insertAdjacentHTML('afterend','<div class="assignHint">'+icon('info',16)+'<span>保留已有店铺，仅保存到本地草稿，不会提交至 Temu。</span></div>')
  dlg.querySelector('footer').insertAdjacentHTML('afterbegin','<div id="assignSummary" role="status"></div>')
  const boxes=all('#shopRows input')
  function toggleProducts(rows,checked){
    for(const p of rows){
      if(included.has(p.id)===checked)continue
      if(checked)included.add(p.id)
      else included.delete(p.id)
      for(const s of p.stores)existing.set(s,(existing.get(s)||0)+(checked?1:-1))
    }
  }
  function checkAll(input,total,count,label){
    input.disabled=!total
    input.checked=!!total&&count===total
    input.indeterminate=count>0&&!input.checked
    input.nextElementSibling.textContent=label+'（'+total+'）'
  }
  function summary(){
    let skips=0
    for(const s of targets)skips+=existing.get(s)||0
    const added=included.size*targets.size-skips
    for(const box of boxes){
      box.checked=targets.has(box.value)
      const count=existing.get(box.value)||0
      box.parentElement.querySelector('small').textContent=count===included.size&&count?'已全部分配':count?'已有 '+count+' 件':''
    }
    const visible=shopMatches.reduce((n,s)=>n+targets.has(s),0)
    $('#targetTotal').textContent=(visible<targets.size?'含筛选外 '+(targets.size-visible)+' 家　':'')+targets.size+' / '+stores.length
    checkAll($('#shopAll'),shopMatches.length,visible,shopMatches.length===stores.length?'全选店铺':'全选匹配店铺')
    $('#clearTargets').disabled=!targets.size
    const hint=!included.size?'请选择本次商品':!targets.size?'请选择目标店铺':!added?'所选商品均已分配到这些店铺':
      '新增 <b>'+added+'</b> 条分配'+(skips?'，跳过 '+skips+' 条重复':'')
    $('#assignSummary').innerHTML='<strong>'+included.size+' 件商品 × '+targets.size+' 家店铺</strong><small>'+hint+'</small>'
    submit.disabled=!added
  }
  function review(){
    $('#pickPrev').disabled=!offset
    $('#pickNext').disabled=offset+size>=matches.length
    $('#pickPage').textContent=(matches.length?offset/size+1:0)+' / '+Math.ceil(matches.length/size)
    $('#pickRows').innerHTML=matches.slice(offset,offset+size).map((p,i)=>
      '<label><input type="checkbox" data-review="'+i+'" '+(included.has(p.id)?'checked':'')+'><span><b title="'+esc(p.title)+'">'+esc(p.title)+'</b>'+
      '<small>'+esc(p.code||p.sku||p.group||'商品 '+p.id)+'</small></span></label>').join('')||'<p>没有匹配的商品</p>'
    $('#pickRows').scrollTop=0
    reviewCount()
  }
  function reviewCount(){
    const count=matches===products?included.size:matches.reduce((n,p)=>n+included.has(p.id),0)
    $('#pickedTotal').textContent=(count<included.size?'含筛选外 '+(included.size-count)+' 件　':'')+included.size+' / '+products.length
    checkAll($('#pickAll'),matches.length,count,matches===products?'全选商品':'全选匹配商品')
  }
  $('#productSearch').oninput=e=>{
    const term=e.target.value.trim().toLowerCase()
    matches=term?products.filter(p=>matchesProduct(p,term)):products
    offset=0
    review()
  }
  $('#pickPrev').onclick=()=>{offset-=size;review()}
  $('#pickNext').onclick=()=>{offset+=size;review()}
  $('#pickAll').onchange=e=>{toggleProducts(matches,e.target.checked);review();summary()}
  $('#pickRows').onchange=e=>{
    toggleProducts([matches[offset+Number(e.target.dataset.review)]],e.target.checked)
    reviewCount()
    summary()
  }
  $('#shopSearch').oninput=e=>{
    const term=e.target.value.trim().toLowerCase()
    shopMatches=stores.filter(s=>s.toLowerCase().includes(term))
    for(const box of boxes)box.parentElement.hidden=!box.value.toLowerCase().includes(term)
    $('#shopRows p').hidden=!!shopMatches.length
    summary()
  }
  function pickShops(list,checked){
    for(const s of list)checked?targets.add(s):targets.delete(s)
    summary()
  }
  $('#shopRows').onchange=e=>pickShops([e.target.value],e.target.checked)
  $('#shopAll').onchange=e=>pickShops(shopMatches,e.target.checked)
  $('#clearTargets').onclick=()=>pickShops(stores,false)
  if(recent.length)$('#reuseTargets').onclick=()=>{
    targets.clear()
    pickShops(recent,true)
    $('#shopSearch').value=''
    $('#shopSearch').dispatchEvent(new Event('input'))
  }
  dlg.querySelector('form').onkeydown=e=>{if(e.key==='Enter'&&e.target.type==='search')e.preventDefault()}
  toggleProducts(products,true)
  review()
  summary()
  async function save(form){
    const names=[...targets]
    const changed=products.filter(p=>included.has(p.id)&&names.some(s=>!p.stores.includes(s)))
    if(!changed.length)throw Error('没有需要新增的店铺分配')
    // 旧接口接收单件时按覆盖保存。跳过重复项后也要保证批量入口始终追加。
    const stores=changed.length===1?[...new Set([...changed[0].stores,...names])]:names
    const controls=[...form.elements].filter(c=>!c.disabled)
    for(const c of controls)c.disabled=true
    submit.textContent='正在保存…'
    dlg.oncancel=e=>e.preventDefault()
    try{
      await api('assign',{items:changed.map(ref),stores})
      previousShops=names
      for(const id of included)selected.delete(id)
      try{await refresh();notify('已为 '+changed.length+' 件商品新增店铺分配'+(selected.size?'，剩余 '+selected.size+' 件可继续分配':''))}
      catch{notify('分配已保存，请刷新列表查看')}
    }finally{
      dlg.oncancel=null
      submit.textContent='保存分配'
      for(const c of controls)c.disabled=false
    }
  }
}
function details(existing=null,{commit,afterSave,readOnly=false}={}){
  if(detailDialog?.open||editor?.saving)return
  const modal=document.createElement('dialog')
  modal.className='productDialog'
  modal.setAttribute('aria-labelledby','detailHeading')
  const body=document.createElement('div')
  modal.append(body)
  document.body.append(modal)
  detailDialog=modal
  const cancel=()=>{if(leave())modal.close()}
  modal.oncancel=e=>{e.preventDefault();cancel()}
  modal.onclose=()=>{
    if(detailDialog===modal){detailDialog=null;editor=queue}
    modal.remove()
  }
  editor=openEditor({root:body,api,icon,esc,existing,readOnly,cancel,
    recent:state.items.filter(p=>p.draft).sort((a,b)=>b.date-a.date).map(p=>p.draft.cid),
    commit:commit||((payload)=>api('draft',payload)),
    done:async result=>{
      modal.close()
      notify(existing?.id?'商品资料已保存':'已保存到预上架商品')
      try{
        state=await api('state')
        if(page<2)list()
        afterSave?.(result)
      }catch{notify('商品已保存，请刷新列表查看')}
    }})
  modal.showModal()
}
async function openSaved(t,afterSave,source){
  const target=$('#body')
  const {p}=await api('detail',{...t,suggest:true})
  if(target.isConnected)details({...t,...p,originalName:p.originalName||source?.originalName},{afterSave})
}
const actions={
  close:()=>dlg.close(),
  menu:()=>$('.workspace').classList.toggle('toggled'),
  help,
  eye:b=>{
    const field=b.parentElement.querySelector('input')
    const visible=field.type==='text'
    field.type=visible?'password':'text'
    b.innerHTML=icon(visible?'eye':'eye-off')
    b.title=visible?'显示密码':'隐藏密码';b.setAttribute('aria-label',b.title)
  },
  logout:async()=>{if(leave()){await api('logout');await load()}},
  nav:(_,id)=>go(id),
  batch:(_,id)=>{page=0;batch=id;selected.clear();number=1;shell()},
  all:()=>{batch=0;number=1;list()},
  probe:()=>checkLibrary(false),
  restore:()=>{$('#folderPath').value=state.folder;$('#pathStatus').replaceChildren()},
  reload:async()=>{await refresh();notify('列表已刷新')},
  prev:()=>turnPage(number-1),
  next:()=>turnPage(number+1),
  selectMatches:()=>{selection.anchor=null;markProducts(selection.found,true)},
  unselect:()=>{selected.clear();selection.count=0;selection.anchor=null;syncSelection()},
  assign:(_,id)=>assign(id),
  manual:()=>details(),
  edit:(_,id)=>openSaved(ref(item(id))),
  photos:async(_,id)=>{
    const {showPhotos}=await import('./groups-view.mjs')
    const {p,media}=await api('detail',ref(item(id)))
    showPhotos({dlg,dialog,icon,esc,row:{...p,count:media.length},photo:i=>({src:'/image?id='+media[i].id,name:media[i].path})})
  },
  delete:(_,id)=>{
    const p=item(id)
    dialog('删除商品','<p>确认删除「'+esc(p.title)+'」及其关联的本地草稿？</p><small>源文件不受影响。此操作无法撤销。</small>','确认删除',
      async()=>{await api('delete',ref(p));await refresh();notify('已删除商品')})
  },
  addUser:()=>dialog('新增普通用户',credentials(true)+'<small>普通用户目前只能登录。</small>','创建用户',
    async f=>{await api('user',{name:f.account.value.trim(),password:f.pwd.value});await refresh();notify('用户已创建')})
}
document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-act]')
  if(!b)return
  try{await actions[b.dataset.act](b,Number(b.dataset.id))}
  catch(error){notify(error.message)}
})
window.addEventListener('beforeunload',event=>{if(editor?.dirty){event.preventDefault();event.returnValue=true}})
window.addEventListener('hashchange',()=>{
  const match=ledgerPath()
  if(!state?.draftLedger||!match)return
  if(page===draftLedger){
    if(dlg.open)dlg.close()
    document.querySelector('.ledgerPreview[open]')?.close()
    ledgerRoute?.(match[1])
  }else if(!document.querySelector('dialog[open]'))go(draftLedger,location.hash)
})
load().catch(()=>{root.textContent='连接中台服务失败，请确认服务已启动后刷新页面。'})
