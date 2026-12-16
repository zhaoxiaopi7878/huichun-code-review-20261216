import json,sys,os,ssl
from pathlib import Path
from urllib.request import Request,build_opener,HTTPRedirectHandler
from urllib.error import HTTPError,URLError
BASE=Path(os.environ.get("TEMU_UPLOAD","E:/ai工作区/temu-upload")).parent
sys.path.insert(0,str(BASE/"代码/店铺现有商品采集"))
from temu_sessions import load_pool, store_index
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args): return None
def read(kind,cid):
    # 全局类目沿用首家已绑定店铺，只请求该店授权。
    store, owner = next(iter(store_index().items()))
    cookie = load_pool(owner, {store})[store]
    root="https://agentseller.temu.com"
    path="/anniston-agent-seller/category/"+("children/list" if kind=="children" else "template/query")
    body={"showCatEnName":True,"onlySecondHand":False} if kind=="children" else {"catId":cid,"langList":["en"]}
    if kind=="children" and cid: body["parentCatId"]=cid
    if kind=="limits":
        path="/visage-agent-seller/config/common/category/query"
        body={"leafCatId":cid,"configItems":[8]}
    req=Request(root+path,json.dumps(body).encode(),{"Cookie":cookie,"mallid":store,"Origin":root,"Referer":root+"/goods/draft","Content-Type":"application/json","Accept":"application/json"})
    # Only retry an interrupted connection to a read-only endpoint. Never retry a denial.
    for attempt in range(2):
        try:
            with build_opener(NoRedirect).open(req,timeout=6) as r:
                result=json.load(r)
            break
        except URLError as exc:
            if attempt or not isinstance(exc.reason,(ssl.SSLEOFError,ConnectionResetError)):
                raise
    if result.get("success") is False:raise ValueError("unavailable")
    return result["result"]

def spec_limit(value):
    # 模板中的 0 是明确上限。缺失、布尔值和异常数字不能解释为 0。
    if isinstance(value,str):
        value=value.strip()
        if len(value)<=16 and value.isascii() and value.isdecimal():
            value=int(value)
    return value if type(value) is int and 0<=value<2**53 else None

def english(mapping, translations, field):
    """只保留英文显示名，不改写存档中的中文名或选项值。"""
    text=mapping.get("en") if isinstance(mapping,dict) else None
    if isinstance(text,str) and text.strip():
        return text.strip()
    for entry in translations or []:
        if isinstance(entry,dict) and entry.get("lang")=="en":
            text=entry.get(field)
            if isinstance(text,str) and text.strip():
                return text.strip()
    return ""

def clean(raw):
    props=[]
    for p in raw['properties']:
        if not p.get('name'):
            continue
        key=str(p['templatePid'])
        parent=str(p.get('parentTemplatePid') or '')
        parents={}
        for group in p.get('templatePropertyValueParentList') or []:
            for vid in group.get('vidList') or []:
                parents.setdefault(str(vid),[]).extend(str(n) for n in group.get('parentVidList') or [])
        values=[]
        for v in p.get('values') or []:
            if v.get('value') is None:continue
            option=dict(id=str(v['vid']),label=str(v['value']),
                parents=parents.get(str(v['vid'])) or [str(x) for x in v.get('parentVids') or []])
            en=english(v.get('lang2Value'),v.get('propValueLangList'),'value')
            if en:option['en']=en
            if v.get('noteText'):option['note']=v['noteText']
            values.append(option)
        units=p.get('valueUnit') or []
        if isinstance(units,str):units=[units]
        props.append(dict(key=key,name=p['name'],pid=p.get('pid'),ref=p.get('refPid'),
            required=bool(p.get('required')),parent='' if parent=='0' else parent,
            sale=bool(p.get('isSale')),sku=bool(p.get('isSku')),control=p.get('controlType'),
            note=p.get('noteText') or '',minValue=p.get('minValue'),maxValue=p.get('maxValue'),
            precision=p.get('valuePrecision'),numberTitle=p.get('numberInputTitle') or '',
            values=values,max=max(1,int(p.get('chooseMaxNum') or p.get('inputMaxNum') or 1)),
            free=not values or int(p.get('inputMaxNum') or 0)>0,units=[u for u in units if u],
            en=english(p.get('lang2Name'),p.get('refPropLangList'),'nameAlias'),
            chooseTitle=p.get('propertyChooseTitle') or '',important=p.get('isImportant') is True))
    if not props: raise ValueError('empty')
    qualify=raw.get('chooseAllQualifySpec')
    return dict(source="temu",format=2,templateId=raw.get('templateId'),props=props,
                inputMaxSpecNum=spec_limit(raw.get('inputMaxSpecNum')),
                singleSpecValueNum=spec_limit(raw.get('singleSpecValueNum')),
                chooseAllQualifySpec=qualify if isinstance(qualify,bool) else None)


def fetch(kind,cid):
    result=read(kind,cid)
    if kind=="template":return clean(result)
    if kind=="limits":return dict(angleExempt=result.get("matchKnifeTipAngleNotRequired") is True)
    return [dict(id=str(c['catId']),name=c['catName'],leaf=bool(c['isLeaf']))
            for c in result["categoryNodeVOS"] if not c.get('isHidden')]


if __name__=="__main__":
    try:
        kind=sys.argv[1]
        if kind not in ('template','children','limits'):raise ValueError('action')
        out=fetch(kind,int(sys.argv[2]))
        print(json.dumps(dict(data=out),ensure_ascii=False))
    except HTTPError as e:
        print(json.dumps(dict(error='店铺登录已失效或无权限，请在主机更新 Temu 登录。' if e.code in (401,403) else '平台暂时不可用，请稍后重试。')))
    except Exception:
        print(json.dumps(dict(error='暂时无法获取平台数据，请检查店铺登录和网络。')))
