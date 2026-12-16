"""从已有商品只读生成类目索引，不包含店铺、商品或会话信息。"""
from catalog import BASE,clean
from pathlib import Path
from collections import defaultdict,Counter
import json,subprocess
def query(sql):
    data=subprocess.check_output(['mysql','--login-path=product-admin','--default-character-set=utf8mb4',
        '-N','-B','-D','product_center','-e',sql]).decode('utf8')
    for line in data.splitlines():
        if line.strip():yield line.split('\t')
def number(value):
    return int(value) if value.isdecimal() else 0

def build():
    cats={}
    for cid,path,n in query("""SELECT LeafCategoryId,CategoryPath,COUNT(*) AS n FROM collected_products
          GROUP BY 1,2 ORDER BY n DESC,1"""):
        cats[cid]=dict(id=cid,path=[p.strip() for p in path.split('>')],uses=int(n))
    attrs=defaultdict(dict)
    for cid,name,label,vid,pid,ref,key,n in query("""SELECT p.LeafCategoryId,a.AttributeName,a.AttributeValue,
            a.ValueId,a.PropertyId,a.ReferencePropertyId,a.TemplatePropertyId,COUNT(*) AS n
            FROM collected_products p JOIN collected_attributes a USING(MallId,ProductId,RecordNumber)
            WHERE a.AttributeName IS NOT NULL AND a.AttributeValue IS NOT NULL
            GROUP BY 1,2,3,4,5,6,7 ORDER BY n DESC,2,3"""):
        if not label.strip() or len(label)>200:continue
        prop=attrs[cid].setdefault(name,dict(key=str(number(key) or 'h'+str(len(attrs[cid]))),name=name,
            pid=number(pid),ref=number(ref),values=[],free=True,max=1))
        if not any(v['label']==label for v in prop['values']):
            prop['values'].append(dict(id=str(number(vid)),label=label))
    templates={}
    for k in cats:
        props=list(attrs[k].values())
        assert len(set(p['key'] for p in props))==len(props) and props,k
        templates[k]=dict(source='history',props=props)
    for file in (BASE/'temu-monitor/logs').glob('session*.jsonl'):
        for line in file.open(encoding='utf8'):
            if '/category/template/query' not in line:continue
            record=json.loads(line)
            if not record.get('resp_body') or not record.get('url','').endswith('/category/template/query'):continue
            cid=str(json.loads(record['postData'])['catId'])
            if cid in cats:
                tpl=clean(json.loads(record['resp_body'])['result'])
                tpl['source']='snapshot'
                for prop in tpl['props']:
                    if prop['name'] in ('品牌','品牌名') and not prop['values']:
                        prop['values']=attrs[cid].get(prop['name'],{}).get('values',[])
                templates[cid]=tpl
    output=Path(__file__).with_name('catalog.json')
    output.write_text(json.dumps(dict(cats=list(cats.values()),templates=templates),ensure_ascii=False,separators=(',',':')),encoding='utf8')
    print(len(cats),Counter(x['source'] for x in templates.values()),output.stat().st_size)
if __name__=='__main__': build()
