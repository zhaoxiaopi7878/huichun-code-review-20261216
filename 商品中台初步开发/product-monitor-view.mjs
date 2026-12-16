const outcomes={
  unread:'未读取',expired:'登录失效',denied:'访问受限',changed:'授权有变',unbound:'待绑定',
  local_error:'授权记录异常',limited:'平台限流',network:'连接失败',incomplete:'清单不完整',unavailable:'读取失败'
}
const statusNames=new Map([[100,'在售中'],[0,'未发布到站点'],[200,'已下架 / 已终止'],[300,'已删除']])
const format=new Intl.NumberFormat('zh-CN')
const clock=new Intl.DateTimeFormat('sv-SE',{dateStyle:'short',timeStyle:'short',timeZone:'Asia/Shanghai'})
const date=t=>t?clock.format(t):'—'
const day=t=>date(t).slice(0,10)
const amount=n=>n==null?'—':format.format(n)
function metric(p,key){
  if(!p[key+'Partial'])return amount(p[key])
  const note=p.count?'共 '+p.count+' 个商品，其中 '+p[key+'Known']+' 个有数据，仅合计已知值':'仅合计有数据的 SKU'
  return '<span title="'+note+'">'+amount(p[key])+'<sup aria-label="部分数据">*</sup></span>'
}
const onSale=p=>p.styles.some(s=>s.status===100)
const changed=p=>p.styles.some(s=>s.previous)
const shortName=s=>s.name||s.id
const statusName=s=>s.status===200&&[1,2].includes(s.secondary)?(s.secondary===1?'已下架':'已终止'):
  statusNames.get(s.status)??(s.status===null?'状态未知':'状态 '+s.status)
const difference=p=>p.previousTotal!=null&&p.total!=null?p.total-p.previousTotal:null
const signed=n=>n>0?'+'+amount(n):amount(n)
const conditions=[
  ['全部商品',()=>true],
  ['在售且实库存为零',p=>onSale(p)&&p.stock===0&&!p.stockPartial],
  ['在售且近 7 天无销量',p=>onSale(p)&&p.week===0],
  ['近 7 天有销量',p=>p.week>0],
  ['销售状态有变',changed],
  ['累计销量增加',p=>difference(p)>0]
]
const orders=[['week','近 7 天销量从高到低'],['today','今日销量从高到低'],['total','累计销量从高到低'],
  ['stock','实库存从低到高'],['createdAt','最新创建优先']]
const pageSizes=[10,20,50,100,200]
const pageSizeKey='product-monitor.pageSize'

function savedPageSize(){
  try{
    const size=Number(localStorage.getItem(pageSizeKey))
    if(pageSizes.includes(size))return size
  }catch{} // 浏览器禁用本地存储时仍可在当前页面切换。
  return 20
}

function duration(start,end=performance.now()){
  const seconds=Math.floor((end-start)/1000)
  return (seconds>=60?Math.floor(seconds/60)+' 分 ':'')+seconds%60+' 秒'
}
function fileSize(bytes){
  if(bytes<1024)return bytes+' B'
  if(bytes<1048576)return (bytes/1024).toFixed(1)+' KB'
  return (bytes/1048576).toFixed(2)+' MB'
}
function progressText({stage,page,done,total,received,bytes}){
  const message={identity:'核验店铺授权',page:'读取第 '+page+' 页',verify:'核对商品归属',saving:'保存监控数据'}
  const parts=[message[stage]||'正在连接店铺']
  if(stage==='page'&&total==null)parts.push('获取总款数')
  if(total!=null)parts.push('已读 '+amount(done)+' / '+amount(total)+' 款')
  if(received)parts.push('已接收 '+fileSize(received)+(bytes?' / '+fileSize(bytes):''))
  return parts.join(' · ')
}

// 按实际返回的阶段推进。首页尚无总款数时只计授权和接收进度，最后留出核验和保存两步。
function storePercent({stage,done,total,received,bytes}){
  if(stage==='saving')return 97
  if(stage==='verify')return 90
  if(stage!=='page')return 0
  if(total==null)return 5+10*(bytes?received/bytes:received?0.5:0)
  return total?15+75*done/total:90
}

function summarize(stores){
  const products=stores.flatMap(s=>s.products)
  const count=stores.some(s=>s.readAt)?products.length:null
  const totals={count,selling:count&&products.filter(onSale).length}
  for(const key of ['today','week','total']){
    const known=products.filter(p=>p[key]!=null)
    totals[key+'Known']=known.length
    totals[key]=known.length?known.reduce((sum,p)=>sum+p[key],0):count===0?0:null
    totals[key+'Partial']=known.length>0&&(known.length<products.length||known.some(p=>p[key+'Partial']))
  }
  return totals
}

// 跨日保留快照里的历史数值供详情核对，但不混进今天的销量。
function forDisplay(store,today){
  const sameDay=store.readAt&&day(store.readAt)===today
  const products=store.products.map(p=>({...p,store,today:sameDay?p.today:null,todayPartial:sameDay&&p.todayPartial}))
  return {...store,products}
}

function matches(p,term){
  const includes=v=>v?.toLowerCase().includes(term)
  return !term||[p.name,p.id,p.category,p.store.name].some(includes)||
    p.styles.some(s=>includes(s.skc)||includes(s.code)||s.skus.some(k=>includes(k.id)||includes(k.code)))
}

export function showMonitor({root,api,icon,esc,empty,dialog,notify,canCheck}){
  let stores=[],current='',status='',condition=0,term='',order='week',page=1,shown=[]
  let perPage=savedPageSize()
  let busy=false,batch=null,error='',timer,ticker
  const picked=new Set()
  const $=s=>root.querySelector(s)
  const select=(name,label,options)=>'<div class="select">'+icon('list-filter',15)+
    '<select aria-label="'+label+'" data-'+name+'>'+options.map(([key,label])=>
      '<option value="'+key+'">'+label+'</option>').join('')+'</select>'+icon('chevron-down',15)+'</div>'
  root.innerHTML=`<div class="monitor">
    <section class="panel">
      <div class="pmHeader">
        <h2>店铺概览</h2><span class="pmCoverage"></span>
        <button class="link" data-info>${icon('info',15)}数据口径</button>
        <div class="push"></div>
        <label title="仅在监控页面打开时生效"><input type="checkbox" data-auto>每 30 分钟读取</label>
        <button class="square" aria-label="刷新本地记录" title="刷新本地记录" data-load>${icon('refresh-cw',16)}</button>
        <button class="primary" data-read-all>${icon('download',17)}<span>读取可用店铺</span></button>
      </div>
      <div class="pmMessages" aria-live="polite"></div>
      <div class="pmShops"></div>
    </section>
    <section class="panel pmList">
      <div class="pmHeader">
        <h2>商品明细</h2><span class="pmScope"></span>
        <div class="push"></div>
        <div class="field">${icon('search',16)}<input type="search" maxlength="200" aria-label="搜索商品" placeholder="商品名、货号、SPU / SKC / SKU"></div>
        ${select('condition','经营筛选',conditions.map(([label],i)=>[i,label]))}
        ${select('order','商品排序',orders)}
      </div>
      <div class="pmStatuses" role="group" aria-label="按商品状态筛选"></div>
      <div class="pmResults"></div>
    </section>
  </div>`

  function info(){
    dialog('商品监控数据口径',`<div class="guide">
      <h3>数据时间</h3><p>每家店按北京时间显示最近成功读取时间。读取失败会保留旧数据。汇总包含表中已读取的店铺，跨日快照的今日销量留空。开启定时读取后，每 30 分钟读取一次全部可用店铺，离开此页即停止。</p>
      <h3>读取进度</h3><p>每家店权重相同，按授权、读取款式、核验和保存的进展累计。已处理家数包含失败和沿用近期结果的店铺。中途追加店铺或重新读取时，百分比保留在已达到的位置，直到新进度追上。</p>
      <h3>商品和状态</h3><p>同店同一商品只计一次。任一款式在售即计入在售商品。多款商品可能命中多个状态筛选。状态变化与上次成功读取的同一款式对比。</p>
      <h3>销量与库存</h3><p>今日销量和实库存按 SKU 加总。近 7 天销量取平台返回值，多款商品仅在详情中按款列出。累计销量按商品去重。供货价来自 SKU，不能据此推算成交额。</p>
      <h3>缺失数据</h3><p>「—」表示没有可用值，「*」表示只合计了有数据的部分。实库存不等于可售库存。零库存和零销量筛选仅包含对应指标完整的在售商品。</p></div>`)
  }

  function badge(style){
    return '<span class="pmBadge pmS'+style.status+'">'+esc(statusName(style))+'</span>'
  }
  function price(sku){
    if(sku.price==null||!sku.currency)return '—'
    if(sku.currency==='CNY')return '¥'+(sku.price/100).toFixed(2)
    return esc(sku.currency)+' '+sku.price+'（最小单位）'
  }
  function details(p){
    const {store}=p,delta=difference(p)
    const sections=p.styles.map(s=>`<section>
      <div class="pmStyle"><b>SKC ${s.skc}</b>${s.code?'<span>款号 '+esc(s.code)+'</span>':''}
        ${s.previous?'<small>上次为'+esc(statusName(s.previous))+'</small>':''}${badge(s)}
        <span>近 7 天销量 <b>${amount(s.week)}</b></span></div>
      ${!s.skus.length?'<small>平台未返回此款的 SKU 明细。</small>':
        '<div class="scroll"><table><thead><tr><th>规格 / SKU</th><th>货号</th><th>读取当日销量</th><th>实库存</th><th>供货价</th></tr></thead><tbody>'+
        s.skus.map(k=>'<tr><td>'+esc(k.spec||'默认规格')+'<small>SKU '+k.id+'</small></td><td>'+esc(k.code||'—')+
          '</td><td>'+amount(k.today)+'</td><td>'+amount(k.stock)+'</td><td>'+price(k)+'</td></tr>').join('')+'</tbody></table></div>'}
      </section>`).join('')
    dialog('商品经营明细',`<div class="pmDetail">
      <h3>${esc(p.name||p.id)}</h3>
      <p>${esc(shortName(store))}（店铺 ID ${store.id}）　SPU ${p.id}　${esc(p.category)}</p>
      <small>创建于 ${date(p.createdAt)}　读取于 ${date(store.readAt)}（北京时间）</small>
      <p>累计销量 <b>${amount(p.total)}</b> 件${delta==null?'':'　较 '+date(store.previousAt)+' 变化 <b>'+signed(delta)+'</b> 件'}</p>
      ${sections}</div>`,null,null,true)
  }

  function shopRow(s,stats,max){
    const id=s?.id||'',selected=id===current
    const state=s&&(s.blocked?s.health:s.state)
    const reading=id&&batch?.running.has(id)
    const name=s?shortName(s):'全部店铺'
    const hint=reading?'读取中':outcomes[state]
    const when=s?.readAt?date(s.readAt).slice(5):''
    const share=s&&max&&stats.week?Math.max(1,Math.round(stats.week/max*100)):0
    return `<tr class="${selected?'pmSelected':''} ${s?'':'pmTotal'}">
      <td><div class="pmShopName"><input type="checkbox" data-pick="${id}" aria-label="选择${esc(name)}"
        ${picked.has(id)?'checked':''} ${s?.blocked||busy||batch?.active?'disabled':''}>
        <button data-shop="${id}" title="${esc(name+(s?' · '+id:''))}" aria-pressed="${selected}">
        ${icon(s?'store':'boxes',16)}<span>${esc(name)}</span></button></div></td>
      <td data-label="商品">${amount(stats.count)}</td>
      <td data-label="在售">${amount(stats.selling)}</td>
      <td data-label="今日销量">${metric(stats,'today')}</td>
      <td data-label="近 7 天销量"><div class="pmWeek">${share?'<i style="--share:'+share+'%"></i>':''}<b>${metric(stats,'week')}</b></div></td>
      <td data-label="累计销量">${metric(stats,'total')}</td>
      <td class="pmTime" title="${s?.attemptedAt?'上次尝试 '+date(s.attemptedAt):''}">
        ${hint?'<span class="'+(reading?'pmReading':state==='unread'?'':'pmWarn')+'">'+hint+'</span>':''}
        ${when?'<time datetime="'+new Date(s.readAt).toISOString()+'">'+(hint?'上次 ':'')+when+'</time>':''}
        ${s?'':'北京时间'}</td>
      <td>${!s?'':s.blocked?(canCheck?'<button data-act="nav" data-id="6" class="link">查授权</button>':'待复查'):
        '<button class="link" data-read="'+id+'" aria-label="读取 '+esc(name)+'" '+(busy||reading||(batch?.active&&batch.stop)?'disabled':'')+'>读取</button>'}</td>
    </tr>`
  }
  function cumulativePercent(){
    let sum=batch.done*100
    for(const job of batch.running.values())sum+=job.percent
    // 追加店铺、重试或取消未完成的任务时，保留已经显示的进度。
    batch.percent=Math.max(batch.percent,Math.floor(sum/batch.size))
    return batch.percent
  }
  function progressPanel(){
    if(!batch)return ''
    const {active,stop,done,size,running,failed,reused}=batch
    const percent=cumulativePercent()
    const label=active?(stop?'正在停止':'正在读取店铺商品'):stop?'已停止读取':failed===size?'读取失败':failed?'部分读取失败':'读取完成'
    const tracks=[...running.values()].map(job=>`<div class="pmTrack" data-task="${job.id}">
      <small class="pmLive" aria-live="off"><b title="${esc(job.name)}">${esc(job.name)}</b>
        <span class="pmStage"></span><span class="pmElapsed"></span></small>
    </div>`).join('')
    return `<div class="pmProgress ${active?'':stop||failed?'pmInterrupted':'pmComplete'}">
      <div class="pmBatch"><b>${label}</b><span>已处理 ${done} / ${size} 家${failed?'，失败 '+failed+' 家':''}${reused?'，沿用近期结果 '+reused+' 家':''}</span>
      ${active?'<button class="link" data-stop '+(stop?'disabled':'')+'>'+(stop?'正在停止':'停止读取')+'</button>':
        '<span>用时 '+duration(batch.started,batch.finished)+'</span>'}</div>
      <div class="pmTracks">${tracks}</div>
      <div class="pmMeter">
        <progress aria-label="店铺累计处理进度" max="100" value="${percent}"></progress>
        <b class="pmPercent" aria-hidden="true">${percent}%</b>
      </div>
    </div>`
  }
  // 下载时仅更新对应店铺的文字和累计条，避免重绘商品列表或打断筛选。
  function reportProgress(job,event){
    job.event=event
    if(event.stage==='restart')job.restarted=true
    updateJob(job)
    const percent=storePercent(event)
    if(percent<=job.percent)return
    job.percent=percent
    const last=batch.percent
    if(cumulativePercent()===last)return
    $('.pmMeter progress').value=batch.percent
    $('.pmPercent').textContent=batch.percent+'%'
  }
  function updateJob(job){
    const track=$('[data-task="'+job.id+'"]')
    if(!track)return
    const {stage}=job.event
    const text=stage==='restart'?'商品总数变化，正在重新读取':(job.restarted&&stage==='page'?'总数有变，重新':'')+progressText(job.event)
    track.querySelector('.pmStage').textContent=text
    track.querySelector('.pmElapsed').textContent=duration(job.started)
  }
  function showSelection(){
    const boxes=[...root.querySelectorAll('[data-pick]:not([data-pick=""])')]
    for(const box of boxes)box.checked=picked.has(box.dataset.pick)
    const all=$('[data-pick=""]')
    if(all){
      const count=stores.filter(s=>!s.blocked).length
      all.disabled=busy||batch?.active||!count
      all.checked=count>0&&picked.size===count
      all.indeterminate=picked.size>0&&!all.checked
    }
    $('[data-read-all] span').textContent=picked.size?'读取已选（'+picked.size+'）':'读取可用店铺'
  }
  function overview(){
    const targets=stores.filter(s=>!s.blocked)
    const allowed=new Set(targets.map(s=>s.id))
    for(const id of picked)if(!allowed.has(id))picked.delete(id)
    $('[data-read-all]').disabled=busy||batch?.active||!targets.length
    $('[data-load]').disabled=busy||!!batch?.active
    $('[data-auto]').disabled=!targets.length
    $('.pmCoverage').textContent=stores.length?'已读取 '+stores.filter(s=>s.readAt).length+' / '+stores.length+' 家':''
    const issues=stores.some(s=>s.blocked||!['ok','unread'].includes(s.state))
    const trackOffset=$('.pmTracks')?.scrollTop||0
    $('.pmMessages').innerHTML=progressPanel()+(error?'<div role="alert">'+esc(error)+'</div>':'')+
      (issues?'<div class="pmNotice">异常店铺保留上次数据。授权异常请先到「店铺授权检测」复查，其他失败可稍后重读。</div>':'')
    batch?.running.forEach(updateJob)
    if(trackOffset&&$('.pmTracks'))$('.pmTracks').scrollTop=trackOffset
    if(!stores.length){
      $('.pmShops').innerHTML=busy?empty('正在读取本地记录','','loader-circle'):
        error?'':empty('尚未绑定店铺','在主机绑定 Temu 店铺后，刷新本地记录。','store')
      return
    }
    const stats=stores.map(s=>summarize([s]))
    const max=Math.max(...stats.map(s=>s.week||0))
    const offset=$('.pmShopScroll')?.scrollTop||0
    $('.pmShops').innerHTML=`<div class="pmShopScroll"><table><thead><tr><th>店铺</th><th>商品</th><th>在售</th>
      <th>今日销量</th><th>近 7 天销量</th><th>累计销量</th><th>最近成功读取</th><th></th>
      </tr></thead><tbody>${shopRow(null,summarize(stores),max)}${stores.map((s,i)=>shopRow(s,stats[i],max)).join('')}</tbody></table></div>
      <p class="pmFoot">勾选店铺可同时读取，点店名筛选商品。销量单位为件，* 仅合计已知值，— 表示暂无数据。</p>`
    $('.pmShopScroll').scrollTop=offset
    showSelection()
  }

  function itemRow(p,i){
    const labels=[...new Map(p.styles.map(s=>[statusName(s),s])).values()]
    const delta=difference(p)
    return `<tr>
      <td><button class="pmName" data-detail="${i}" title="${esc(p.name)}">${esc(p.name||p.id)}</button>
        <small>${esc(shortName(p.store))}　SPU ${p.id}</small></td>
      <td>${labels.map(badge).join(' ')}${changed(p)?'<small class="pmWarn">状态有变</small>':''}</td>
      <td data-label="今日销量">${metric(p,'today')}</td>
      <td data-label="近 7 天销量"><b>${amount(p.week)}</b></td>
      <td data-label="累计销量">${amount(p.total)}${delta?'<small title="较上次读取变化" class="'+(delta>0?'green':'pmWarn')+'">'+signed(delta)+'</small>':''}</td>
      <td data-label="实库存" class="${conditions[1][1](p)?'pmWarn':''}">${metric(p,'stock')}</td>
      <td><button class="link" data-detail="${i}">详情${icon('chevron-right',14)}</button></td>
    </tr>`
  }
  function products(){
    const shop=stores.find(s=>s.id===current)
    $('.pmScope').textContent=shop?shortName(shop):'全部店铺'
    const candidates=(shop?[shop]:stores).flatMap(s=>s.products).filter(p=>conditions[condition][1](p)&&matches(p,term))
    const matchStatus=(p,k)=>k===''||p.styles.some(s=>k==='other'?!statusNames.has(s.status):String(s.status)===k)
    const filters=[['','全部'],...statusNames]
    if(status==='other'||candidates.some(p=>matchStatus(p,'other')))filters.push(['other','其他状态'])
    $('.pmStatuses').innerHTML=filters.map(([key,label])=>'<button data-status="'+key+'" aria-pressed="'+(status===String(key))+'">'+
      label+'<span>'+amount(candidates.filter(p=>matchStatus(p,String(key))).length)+'</span></button>').join('')
    const found=candidates.filter(p=>matchStatus(p,status)).sort((a,b)=>{
      if(a[order]==null||b[order]==null)return Number(a[order]==null)-Number(b[order]==null)
      return (order==='stock'?a[order]-b[order]:b[order]-a[order])||(b.total??-1)-(a.total??-1)
    })
    const pages=Math.max(1,Math.ceil(found.length/perPage))
    page=Math.min(pages,page)
    shown=found.slice((page-1)*perPage,page*perPage)
    if(!shown.length){
      const read=shop?shop.readAt:stores.some(s=>s.readAt)
      $('.pmResults').innerHTML=!read?empty('尚未读取商品','点击「读取可用店铺」或单独读取一家店铺。','store'):
        term||status||condition?empty('没有符合条件的商品','请调整搜索词或筛选条件。','folder-search'):
          empty('店铺暂无商品','本次平台清单为空。','package-open')
      return
    }
    $('.pmResults').innerHTML=`<table class="pmProducts"><thead><tr><th>商品 / 店铺</th><th>销售状态</th>
      <th>今日销量</th><th>近 7 天销量</th><th>累计销量</th><th>实库存</th><th></th></tr></thead>
      <tbody>${shown.map(itemRow).join('')}</tbody></table>
      <div class="pager">
        <div class="inline">共 ${amount(found.length)} 个商品
          <select aria-label="每页商品数量" data-page-size>
            ${pageSizes.map(size=>`<option value="${size}" ${size===perPage?'selected':''}>每页 ${size} 个</option>`).join('')}
          </select>
        </div>
        <div class="inline pmPageNav">
          <button class="square" data-page="-1" aria-label="上一页" ${page===1?'disabled':''}>${icon('chevron-left')}</button>
          ${pages>1?'<select aria-label="跳转页码" data-jump>'+Array.from({length:pages},(_,i)=>'<option value="'+(i+1)+'" '+(page===i+1?'selected':'')+'>'+(i+1)+' / '+pages+'</option>').join('')+'</select>':'1 / 1'}
          <button class="square" data-page="1" aria-label="下一页" ${page===pages?'disabled':''}>${icon('chevron-right')}</button>
        </div>
      </div>`
  }
  function goToPage(number){
    page=number
    products()
    $('.pmList').scrollIntoView({block:'start'})
  }
  function draw(){
    if(!root.isConnected)return
    if(!stores.some(s=>s.id===current))current=''
    overview()
    $('.pmList').hidden=!stores.length
    if(stores.length)products()
  }

  function schedule(){
    clearTimeout(timer)
    if(!$('[data-auto]').checked||!root.isConnected||!stores.some(s=>!s.blocked))return
    timer=setTimeout(()=>{if(root.isConnected)read('',true)},30*60*1000)
  }
  function stopReading(except){
    batch.stop=true
    for(const request of batch.requests)if(request!==except)request.abort()
    $('[data-auto]').checked=false
  }
  async function read(id,automatic=false){
    if(busy||batch?.active&&(!id||batch.stop||batch.running.has(id)))return
    // 记录用户勾选时的范围，避免重载后已选店铺被解绑却意外读了全部店铺。
    const selection=id?new Set([id]):automatic?new Set():new Set(picked)
    if(!batch?.active){error='';batch=null}
    if(!id){
      busy=true
      draw()
      try{
        const res=await api('product-monitor')
        if(!root.isConnected)return
        const today=day(Date.now())
        stores=res.stores.map(s=>forDisplay(s,today))
      }catch(e){error=e.message||'无法读取本地记录。';return}
      finally{busy=false;draw();schedule()}
    }
    if(id===undefined)return
    const chosen=stores.filter(s=>!s.blocked&&(!selection.size||selection.has(s.id)))
    if(!chosen.length){error='没有可读取的店铺，请先检查店铺授权。';draw();return}
    if(!batch){
      clearTimeout(timer)
      batch={started:performance.now(),size:0,done:0,percent:0,failed:0,reused:0,active:true,stop:false,running:new Map(),requests:new Set()}
      ticker=setInterval(()=>{
        if(!root.isConnected){clearInterval(ticker);return}
        batch.running.forEach(job=>{
          const display=$('[data-task="'+job.id+'"] .pmElapsed')
          if(display)display.textContent=duration(job.started)
        })
      },1000)
    }
    const pending=new Map()
    const request=new AbortController()
    batch.requests.add(request)
    batch.size+=chosen.length
    for(const s of chosen){
      const age=Date.now()-s.attemptedAt
      if(s.attemptedAt&&age>=0&&age<30000){
        batch.reused++
        batch.done++
        if(s.state!=='ok')batch.failed++
        continue
      }
      pending.set(s.id,s)
      batch.running.set(s.id,{id:s.id,name:shortName(s),started:performance.now(),event:{},percent:0})
    }
    function receive(event){
      const key=event.store?.id||event.storeId
      const target=pending.get(key)
      if(!target||request.signal.aborted)return
      if(event.progress){
        if(root.isConnected)reportProgress(batch.running.get(key),event.progress)
        return
      }
      if(event.error){
        error=shortName(target)+' · '+event.error
        batch.failed++
      }else{
        const {store}=event
        stores[stores.indexOf(target)]=forDisplay(store,day(Date.now()))
        if(store.state!=='ok')batch.failed++
        if(store.state==='limited'){
          error='平台限制了请求，未完成的店铺保留上次数据。请稍后重试。'
          stopReading(request)
        }
      }
      pending.delete(key)
      batch.running.delete(key)
      batch.done++
      draw()
    }
    try{
      const targets=[...pending.values()].map(s=>({storeId:s.id,updated:s.updated}))
      if(!targets.length)return
      overview()
      if(id){
        const result=await api('product-monitor',targets[0],false,progress=>receive({storeId:id,progress}),request.signal)
        receive(result)
      }else{
        const result=await api('product-monitor',{targets},false,receive,request.signal)
        if(result.limited)stopReading(request)
        if(pending.size&&!batch.stop)throw Error('部分店铺未返回结果，请刷新本地记录核对。')
      }
    }catch(e){
      if(!request.signal.aborted){
        error=e.message||'无法读取店铺，请检查中台连接。'
        batch.failed+=pending.size
        batch.done+=pending.size
      }
    }finally{
      for(const key of pending.keys())batch.running.delete(key)
      batch.requests.delete(request)
      if(!batch.requests.size){
        clearInterval(ticker)
        batch.active=false
        batch.finished=performance.now()
        schedule()
      }
      draw()
    }
  }
  root.oninput=e=>{
    if(e.target.type!=='search')return
    term=e.target.value.trim().toLowerCase()
    page=1
    products()
  }
  root.onchange=e=>{
    if(e.target.matches('[data-pick]')){
      const id=e.target.dataset.pick
      for(const s of stores)if(!s.blocked&&(!id||id===s.id)){
        if(e.target.checked)picked.add(s.id)
        else picked.delete(s.id)
      }
      showSelection()
      return
    }
    if(e.target.matches('[data-jump]'))return goToPage(Number(e.target.value))
    if(e.target.matches('[data-page-size]')){
      const size=Number(e.target.value)
      if(!pageSizes.includes(size))return
      perPage=size
      try{localStorage.setItem(pageSizeKey,String(size))}catch{}
      return goToPage(1)
    }
    if(e.target.matches('[data-auto]')){
      schedule()
      if(e.target.checked)notify('每 30 分钟读取一次可用店铺，离开监控页即停止。')
      return
    }
    if(e.target.matches('[data-condition]'))condition=Number(e.target.value)
    else if(e.target.matches('[data-order]'))order=e.target.value
    else return
    page=1
    products()
  }
  root.onclick=e=>{
    const button=e.target.closest('button')
    if(!button||button.disabled)return
    const d=button.dataset
    if('info' in d)info()
    else if('load' in d)read()
    else if('readAll' in d)read('')
    else if('read' in d)read(d.read)
    else if('stop' in d&&batch?.active){
      stopReading()
      overview()
    }else if('shop' in d){
      current=d.shop
      page=1
      draw()
      $('[data-shop="'+current+'"]').focus({preventScroll:true})
    }else if('status' in d){
      status=d.status
      page=1
      products()
      $('[data-status="'+status+'"]').focus({preventScroll:true})
    }else if('page' in d){
      goToPage(page+Number(d.page))
    }else if('detail' in d)details(shown[Number(d.detail)])
  }
  const help=root.closest('.main').querySelector('[data-act="help"]')
  help.title='商品监控数据口径'
  help.setAttribute('aria-label',help.title)
  help.onclick=e=>{e.stopPropagation();info()}
  read()
}
