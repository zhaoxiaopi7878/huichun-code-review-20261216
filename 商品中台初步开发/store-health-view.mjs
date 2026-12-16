const labels={
  unchecked:['未检测','neutral','尚未核对平台授权'],
  valid:['有效','ok','登录有效，账号仍有该店铺的授权'],
  expired:['登录失效','bad','请在主机重新登录对应账号'],
  denied:['访问受限','warn','平台拒绝访问（403），请核对账号权限'],
  changed:['授权有变','bad','账号或该店铺的授权有变，请重新核对'],
  limited:['请求受限','warn','平台暂时限制请求，请稍后再试'],
  network:['连接失败','warn','请检查主机网络后重试'],
  unavailable:['无法确认','warn','平台未返回完整结果，请稍后重试'],
  local_error:['记录异常','bad','请在保存授权的 Windows 用户下检查店铺记录'],
  unbound:['待绑定','warn','缺少账号归属信息，请在主机完成绑定'],
  working:['检测中','work','正在核对登录状态和店铺授权']
}
const showDate=t=>new Date(t).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}).slice(0,16)
const filters=[
  ['全部店铺',()=>true],
  ['需处理',s=>!['valid','unchecked'].includes(s.state)],
  ['未检测',s=>s.state==='unchecked']
]
const expiredFirst=(a,b)=>Number(b.state==='expired')-Number(a.state==='expired')

export function showHealth({root,api,icon,esc,empty,notify}){
  let stores=[],filter=0,busy='',error='',batch=null
  const labelFor=s=>labels[busy===s.id?'working':s.state]||labels.unavailable
  function row(s){
    const [label,tone,hint]=labelFor(s)
    const testing=busy===s.id
    const glyph={ok:'circle-check',bad:'circle-alert',warn:'info',neutral:'history',work:'loader-circle'}[tone]
    return '<tr><td><div class="account"><span>'+icon('store',19)+'</span><div><b>'+esc(s.name||'未命名店铺')+'</b><small>ID '+esc(s.id)+'</small></div></div></td>'+
      '<td class="saved"><span>'+esc(s.alias)+'</span><small>保存于 '+showDate(s.updated)+'</small></td>'+
      '<td class="result"><span class="outcome '+tone+'">'+icon(glyph,15)+label+'</span></td>'+
      '<td class="advice">'+esc(hint)+'<small>'+(s.checkedAt?'上次检测 '+showDate(s.checkedAt):'')+'</small></td>'+
      '<td class="check"><button type="button" data-store="'+esc(s.id)+'" aria-label="检测 '+esc(s.name||s.id)+'" '+(busy?'disabled':'')+'>'+
      (testing?'检测中':s.checkedAt?'重新检测':'检测')+'</button></td></tr>'
  }
  function progress(){
    if(!batch)return ''
    const {done,total,expired,reused,missed,active,stop}=batch
    const current=stores.find(s=>s.id===busy)
    const title=active?(stop?'正在停止':current?'正在检测 '+esc(current.name||current.id):'正在读取店铺清单'):
      stop?'检测已停止':missed?'部分店铺未完成检测':'检测完成'
    const counts=total?'已完成 '+done+' / '+total+' 家 · 登录失效 '+expired+' 家'+
      (reused?' · 沿用近期结果 '+reused+' 家':'')+(missed?' · 未取得结果 '+missed+' 家':''):''
    return '<div class="healthProgress" role="status"><div><b>'+title+'</b><span>'+counts+'</span></div>'+
      (active?'<progress aria-label="全部店铺检测进度" '+(total?'max="'+total+'" value="'+(done+missed)+'"':'')+'></progress>'+
        '<button type="button" class="link" data-stop '+(stop?'disabled':'')+'>停止检测</button>':'')+'</div>'
  }
  function draw(){
    // 只排序展示副本，保留原清单顺序，检测中置顶不会打乱待处理队列。
    const shown=stores.filter(filters[filter][1]).sort(expiredFirst)
    const message=error?'<div class="healthError" role="alert">'+icon('circle-alert',17)+esc(error)+'</div>':''
    const filtersHtml=filters.map(([title,test],i)=>'<button type="button" data-view="'+i+'" aria-pressed="'+(filter===i)+'">'+title+
      '<span>'+stores.filter(test).length+'</span></button>').join('')
    const content=shown.length?'<table><thead><tr><th>店铺</th><th>绑定账号</th><th>授权状态</th><th>检测说明</th><th>操作</th></tr></thead><tbody>'+
      shown.map(row).join('')+'</tbody></table>':busy==='list'?empty('正在读取店铺清单','','loader-circle'):
      error&&!stores.length?'':!stores.length?empty('尚未绑定店铺','请在中台主机完成店铺授权，再刷新清单。','store'):
      empty(filter===1?'没有需要处理的店铺':'所有店铺均已检测','切换至「全部店铺」查看最近的检测结果。','circle-check')
    root.innerHTML='<div class="health"><p class="healthIntro">检测 Temu 登录状态和店铺授权。登录失效的店铺会置顶，并归入「需处理」。</p>'+
      '<section class="panel"><div class="healthBar"><div class="healthFilters" role="group" aria-label="按检测状态筛选">'+filtersHtml+'</div>'+
      '<div class="healthTools"><button type="button" class="reloadStores" data-refresh '+(busy?'disabled':'')+'>'+icon('refresh-cw',16)+'刷新清单</button>'+
      '<button type="button" class="primary" data-check-all '+(busy||!stores.length?'disabled':'')+'>'+icon('shield-check',17)+'检测全部店铺</button></div></div>'+
      progress()+message+'<div aria-busy="'+!!busy+'">'+content+'</div></section></div>'
  }
  async function checkAll(){
    if(busy||!stores.length)return
    filter=0
    error=''
    busy='list'
    batch={done:0,total:0,expired:0,reused:0,missed:0,active:true,stop:false}
    draw()
    try{
      // 点击时按最新授权清单固定范围，与当前筛选无关。
      stores=(await api('store-health')).stores
      const queue=stores.slice().sort(expiredFirst)
      batch.total=queue.length
      if(!queue.length){batch=null;return}
      for(const target of queue){
        if(batch.stop||!root.isConnected)break
        const matches=s=>s.id===target.id&&s.updated===target.updated&&s.alias===target.alias
        let current=stores.find(matches)
        if(!current){batch.missed++;continue}
        const age=Date.now()-current.checkedAt
        if(current.checkedAt && age>=0 && age<10000){
          batch.reused++
        }else{
          busy=target.id
          draw()
          const res=await api('store-health',{storeId:target.id,updated:target.updated})
          stores=res.stores
          current=stores.find(matches)
          if(res.stale||!current){batch.missed++;continue}
        }
        batch.done++
        if(current.state==='expired')batch.expired++
        if(current.state==='limited'){
          batch.stop=true
          error='平台暂时限制请求，已停止后续检测。请稍后再试。'
          break
        }
      }
      if(batch.missed&&!error)error='部分店铺的授权已变更，请刷新清单后重新检测。'
    }catch(e){
      batch.stop=true
      error=e.message||'检测中断，请检查中台连接后重试。'
    }finally{
      busy=''
      if(batch)batch.active=false
      if(root.isConnected)draw()
    }
  }
  async function update(store){
    if(busy)return
    batch=null
    busy=store?.id||'list'
    error=''
    draw()
    try{
      const payload=store?{storeId:store.id,updated:store.updated}:{}
      const res=await api('store-health',payload)
      stores=res.stores
      busy=''
      if(!root.isConnected)return
      if(res.stale)notify('授权已更新，本次结果未保存，请重新检测。')
      else if(store){
        const current=stores.find(s=>s.id===store.id)
        if(current)notify((current.name||current.id)+' · '+labelFor(current)[0])
      }
    }catch(e){error=e.message||'暂时无法检测，请稍后重试。'}
    finally{
      busy=''
      if(root.isConnected){
        draw()
        if(store)root.querySelector('[data-store="'+store.id+'"]')?.focus({preventScroll:true})
      }
    }
  }
  root.onclick=e=>{
    const button=e.target.closest('button')
    if(!button||button.disabled)return
    const {view,store,refresh,checkAll:all,stop}=button.dataset
    if(all!==undefined)checkAll()
    else if(stop!==undefined&&batch?.active){
      batch.stop=true
      draw()
    }else if(view!==undefined){
      filter=Number(view)
      draw()
      root.querySelector('[aria-pressed=true]').focus({preventScroll:true})
    }else if(store)update(stores.find(s=>s.id===store))
    else if(refresh!==undefined)update()
  }
  update()
}
