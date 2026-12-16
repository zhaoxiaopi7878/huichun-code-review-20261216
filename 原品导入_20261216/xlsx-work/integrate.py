from zipfile import ZipFile,ZIP_DEFLATED
from lxml import etree as et
from copy import deepcopy
import re
src=ZipFile(r'D:\下载\原品属性表_WPS修复版.xlsx')
with ZipFile("structured.xlsx") as z:
    parts={f:z.read(f) for f in z.namelist()}
n='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
def grab(f):return et.fromstring(parts[f])
def original(f):return et.fromstring(src.read(f))
def put(f,t):parts[f]=et.tostring(t,encoding='UTF-8',xml_declaration=True,standalone=True)
def sub(node,k,**kw):return et.SubElement(node,n+k,**kw)
def fill(c,s):
    for child in list(c):c.remove(child)
    c.set("t","inlineStr")
    sub(sub(c,'is'),'t').text=s
style='xl/styles.xml'
a,b=grab(style),original(style)
offset={}
for kind in ['fonts','fills','borders','cellXfs']:
    to=a.find(n+kind);old=b.find(n+kind)
    offset[kind]=len(to)
    for obj in list(old):
        if kind=='cellXfs':
            for key,name in [('fontId','fonts'),('fillId','fills'),('borderId','borders')]:
                obj.set(key,str(int(obj.get(key,'0'))+offset[name]))
            obj.set('xfId','0')
        to.append(obj)
    to.set('count',str(len(to)))
put(style,a)
ss=original('xl/sharedStrings.xml')
wpath='xl/workbook.xml';w=grab(wpath)
rpath='xl/_rels/workbook.xml.rels';rels=grab(rpath)
ctype='[Content_Types].xml';ct=grab(ctype)
names=w.find(n+'definedNames')
for name,ref in [('AttributeKeys',"'选项'!$C$2:$FR$2"),('AttributeValues',"'选项'!$C$4:$FR$29"),('PathList',"'类目筛选'!$B$5:$B$428")]:
    sub(names,'definedName',name=name).text=ref
sub(names,'definedName',name='_xlnm._FilterDatabase',localSheetId='6',hidden='1').text="'变动汇总'!$A$1:$C$257"
sub(names,'definedName',name='_xlnm._FilterDatabase',localSheetId='5',hidden='1').text="'类目筛选'!$A$4:$E$1000"
names.find(n+'definedName[@name="OriginalCodeList"]').text="'原品基础信息'!$B$6:INDEX('原品基础信息'!$B$6:$B$2005,COUNTA('原品基础信息'!$B$6:$B$2005))"
w.find(n+'calcPr').set('fullCalcOnLoad','1')
for idx in range(1,5):
    path=f'xl/worksheets/sheet{idx}.xml'
    t=grab(path)
    v=t.find('.//'+n+'sheetView');v.set('zoomScale','90');v.set('zoomScaleNormal','90')
    for dv in t.iter(n+'dataValidation'):
        dv.set('allowBlank','1')
        if dv.get('sqref') in ['F6:F2005','E6:E15005'] and dv.get('type')=='list':
            dv.set('showErrorMessage','0')
            if idx==2:
                dv.set("allowBlank","0");dv.set("showErrorMessage","1");dv.set("errorStyle","warning")
                dv.set("errorTitle","请核对属性值");dv.set("error","该属性值尚未列入选项。确认无误后可继续填写。")
                dv.find(n+'formula1').text='OFFSET(AttributeValues,0,MATCH($D6,AttributeKeys,0)-1,COUNTA(INDEX(AttributeValues,0,MATCH($D6,AttributeKeys,0))),1)'
        else:
            dv.set('showErrorMessage','1');dv.set('errorTitle','请核对输入内容')
            dv.set('error','请从下拉列表选择。' if dv.get('type')=='list' else '请填写大于零的整数。' if dv.get('type')=='whole' else '请填写大于零的数值。')
    put(path,t)
for idx,sname in enumerate(['选项','类目筛选','变动汇总'],5):
    path=f'xl/worksheets/sheet{idx}.xml'
    doc=original(f'xl/worksheets/sheet{idx-3}.xml')
    rid=f'rIdHelper{idx}'
    ele=sub(w.find(n+'sheets'),'sheet',name=sname,sheetId=str(idx))
    ele.set('{'+r+'}id',rid)
    et.SubElement(rels,rels[0].tag,Id=rid,Type=r+'/worksheet',Target='/'+path)
    et.SubElement(ct,'{'+et.QName(ct).namespace+'}Override',PartName='/'+path,ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml')
    for c in doc.iter(n+'c'):
        if c.get('t')=='s':
            st=ss[int(c.findtext(n+'v'))]
            c.remove(c.find(n+'v'))
            c.set('t','inlineStr')
            cell=sub(c,'is')
            for item in st:cell.append(deepcopy(item))
    view=doc.find('.//'+n+'sheetView')
    view.set('zoomScale','90');view.set('zoomScaleNormal','90')
    view.attrib.pop('topLeftCell',None)
    for item in list(view):view.remove(item)
    paneAttrs=[dict(xSplit='2',ySplit='3',topLeftCell='C4',activePane='bottomRight'),dict(ySplit='4',topLeftCell='A5',activePane='bottomLeft'),dict(ySplit='1',topLeftCell='A2',activePane='bottomLeft')][idx-5]
    sub(view,'pane',state='frozen',**paneAttrs)
    rows=doc.find(n+'sheetData')
    cols=doc.find(n+'cols')
    if idx==5:
        cols[0].set('width','33');cols[1].set('width','37')
        for c in cols[2:5]:c.set('width','24')
        rows[1].set('ht','40')
        rows[2].set('ht','50')
        rows[10].set('ht','58')
        for rr in rows[3:29]:
            if float(rr.get('ht',0))<20:rr.set('ht','21');rr.set('customHeight','1')
        # Add the sole pre-existing original value missing from the item form dictionary.
        wet=doc.find('.//'+n+'c[@r="J19"]')
        if wet is None:
            wet=et.Element(n+'c',r='J19',s='19')
            rows[18].insert(9,wet)
        assert wet.find(n+'v') is None and wet.find(n+'is') is None
        fill(wet,'湿巾')
        ends={}
        for rr in rows[3:29]:
            for c in rr:
                if c.get('t')=='inlineStr' or c.find(n+'v') is not None:
                    ends[re.sub('[0-9]','',c.get('r'))]=int(rr.get('r'))
        for dv in doc.iter(n+'dataValidation'):
            k=dv.get('sqref')[:-1]
            assert ends[k]>=4
            dv.find(n+'formula1').text="$%s$4:$%s$%s"%(k,k,ends[k])
    if idx==6:
        cols[0].set('width','18');cols[1].set('width','96');cols[2].set('width','19')
        for j,width in [(4,21),(5,96)]:
            sub(cols,'col',min=str(j),max=str(j),width=str(width),customWidth='1')
        fill(rows[1][2],'在 B2 输入关键词，匹配结果显示在 D、E 列。')
        sub(doc.find(n+'mergeCells'),'mergeCell',ref='C2:E2')
        doc.find(n+'mergeCells').set('count','3')
        fill(rows[2][0],'在 B 列选择筛选条件，或输入关键词后在 E 列筛掉空白。新增类目从第 429 行开始填写。')
        fill(sub(rows[3],'c',r='D4',s='16'),'匹配大类')
        fill(sub(rows[3],'c',r='E4',s='16'),'搜索匹配路径')
        for i,row in enumerate(rows[4:428],5):
            assert int(row.get('r'))==i
            row.set('spans','1:5')
            ww=len(''.join(row[1].itertext()).encode('gbk',errors='replace'))
            row.set("ht",str(18 if ww<=78 else 34 if ww<=152 else 48))
            for k,source in [('D','A'),('E','B')]:
                c=sub(row,'c',r=k+str(i),s='18',t='str')
                sub(c,'f').text=f'IF($B$2="","",IFERROR(IF(SEARCH($B$2,B{i})>0,{source}{i},""),""))'
                sub(c,'v')
        af=et.Element(n+'autoFilter',ref='A4:E1000')
        doc.insert(doc.index(rows)+1,af)
    if idx==7:
        cols[0].set('width','26');cols[1].set('width','62')
        sub(cols,'col',min='3',max='3',width='24',customWidth='1')
        doc.find(n+'autoFilter').set('ref','A1:C257')
    for collection,key in [('col','style'),('row','s'),('c','s')]:
        for c in doc.iter(n+collection):
            if c.get(key) is not None:
                c.set(key,str(int(c.get(key))+offset['cellXfs']))
    put(path,doc)
put(wpath,w);put(rpath,rels);put(ctype,ct)
with ZipFile('integrated.xlsx','w',ZIP_DEFLATED,compresslevel=6) as z:
    for fn,raw in parts.items():z.writestr(fn,raw)
