"""核对本次导入的原值，生成离线核对页。只读。"""
from collections import Counter
from hashlib import sha256
import json
import re
from openpyxl import load_workbook
from originals import HERE, Path, query

source = Path("D:/下载/原品属性表_WPS修复版.xlsx")
digest = sha256(source.read_bytes()).hexdigest()
book = load_workbook(source, read_only=True, data_only=True)
master = list(book["属性合集"].values)
options = list(book["选项"].values)
allowed = {key:{row[i] for row in options[3:1000] if row[i] is not None}
           for i, key in enumerate(options[1]) if i >= 2 and key}
book.close()
records = query(f"""SELECT JSON_ARRAY(来源行,原品码,原品名,类目属性,敏感属性,
  CAST(\x60毛重(g)\x60 AS UNSIGNED),CAST(\x60净重(g)\x60 AS UNSIGNED),\x60长(mm)\x60,\x60宽(mm)\x60,\x60高(mm)\x60,类目ID)
  FROM 原品库 WHERE 文件摘要=X'{digest}' ORDER BY 来源行""")
assert len(records) == len(master)-1 == 256
rows, flags = [], Counter()
for i, row in enumerate(records, 2):
    n, code, name, text, sensitive, gross, net, length, width, height, category = row
    a, b, c, *rest = master[i-1]
    assert n == i and a == code and name == " ".join(b.split()) and (c or "").strip() == (text or "")
    assert rest == row[4:10] and category is None
    attrs = dict(line.split('=', 1) for line in (text or "").splitlines())
    assert len(attrs) == len((text or "").splitlines())
    issues = []
    grams = list(dict.fromkeys(re.findall(r"(\d+(?:\.\d+)?)\s*[gG克]", name)))
    if net and any(float(g) != net for g in grams):
        issues.append("名称含 " + "、".join(g+" g" for g in grams) + f"，净重填 {net} g。请核对含量、容器和包装重量。")
        flags['克数'] += 1
    unit = re.search(r"-(\d+)(ML|G)(?:-|$)", code.upper())
    label = re.search(r"(\d+)\s*(ML|G)", name.upper())
    if unit and label and unit.groups() != label.groups():
        issues.append(f"编码含 {unit[1]}{unit[2]}，名称含 {label[1]}{label[2]}。请核对规格或编号。")
        flags['规格'] += 1
    if code != code.upper():
        issues.append("编码含小写字母，图片组名称中的编码需保持相同大小写。")
        flags['小写'] += 1
    form = attrs.get('物品形式')
    if (sensitive, form) in {('液体','膏体'), ('膏体','固体')}:
        issues.append(f"物流敏感属性填“{sensitive}”，物品形式填“{form}”。请分别核对。")
        flags['形态'] += 1
    for key, value in attrs.items():
        if key in allowed and value not in allowed[key]:
            issues.append(f"“{key}”的值“{value}”未列入本表下拉选项。")
            flags['选项'] += 1
    rows.append(dict(row=n,code=code,name=name,attrs=attrs,sensitive=sensitive,gross=gross,net=net,
                     length=length,width=width,height=height,issues=issues))
print("提示",sum(bool(row['issues']) for row in rows),flags)
assert sum(len(r["attrs"]) for r in rows) == 6934
template = (HERE/"review_template.html").read_text(encoding="utf-8")
assert template.count("__ROWS_JSON__") == 1
payload = json.dumps(rows, ensure_ascii=False, separators=(',',':')).replace("<",r"\u003c")
(HERE/"原品导入核对清单.html").write_text(template.replace("__ROWS_JSON__", payload),encoding="utf-8")
