# 汇纯商品中台 · 源码审阅版

本仓库为独立的代码快照，涵盖商品中台及配套工具。示例仅保留测试所需的类目和场景，已移除店铺经营数据、部署凭据、历史报文和第三方打包脚本。查看代码无需连接店铺或数据库。

项目把 Temu 商品建档、预上架分配、平台草稿核验和店铺监控放到一个工作区。运营人员可以先整理商品资料，再按店铺核对草稿与销售状态。**网页中的批量分配只写入本地记录。** 向平台投递草稿需要单独执行工具，草稿核验成功也不能证明商品已在售。

## 代码阅读顺序

| 业务问题 | 建议从这里开始 | 核对重点 |
| --- | --- | --- |
| 如何建档和编辑商品？ | [前端入口](商品中台初步开发/app.js)、[商品编辑](商品中台初步开发/editor.mjs)、[图片和表格读取](商品中台初步开发/workbook.py) | 图片组、类目、规格和合规字段如何进入预上架列表 |
| 店铺分配保存在哪里？ | [服务端路由](商品中台初步开发/server.mjs)、[本地存储](商品中台初步开发/imports.mjs) | 管理员校验、重复分配、SQLite 持久化 |
| 草稿如何送达并核验？ | [批次控制](商品中台初步开发/draft_batch.py)、[单件处理](商品中台初步开发/draft_from_hub.py)、[投递和回读](temu-upload/商品上架草稿箱代码/save_drafts.py) | 核对目标店铺、失败恢复、防止重复创建 |
| 如何追溯每笔记录？ | [草稿明细](商品中台初步开发/draft_ledger.py)、[表结构](商品中台初步开发/draft_ledger.sql)、[回执归档](temu-upload/商品上架草稿箱代码/archive_db.py) | 区分已核验、待核对和正式商品状态 |
| 怎么看各店销量和库存？ | [店铺监控](商品中台初步开发/product-monitor.mjs)、[平台数据读取](商品中台初步开发/product_monitor.py)、[授权检查](商品中台初步开发/store_health.py) | 统计口径、数据时点、授权变更和失败时的缓存处理 |

### 配套模块

- [商品中台使用说明](商品中台初步开发/README.md) 介绍页面、服务、后台脚本和验证场景。
- [店铺现有商品采集](代码/店铺现有商品采集/README.md) 管理本机店铺授权、采集进度与历史数据导入。
- [商品及草稿工具](temu-upload/README.md) 提供 Excel 模板、批量预检、投递和归档。核心逻辑位于 [商品上架草稿箱代码](temu-upload/商品上架草稿箱代码/)。
- [原品导入](原品导入_20261216/originals.py) 和 [上架分配](上架分配/scripts/allocate_shared.mjs) 是独立工具。运营任务轮流分配和网页内按商品分配店铺分别运行。
- [浏览器扩展](temu-cookie-ext/) 和 [诊断工具](temu-monitor/) 独立于中台页面，仅做源码审阅时无需运行。

## 如何核对实现

代码审阅可以从上表的业务问题入手，沿入口追到数据读写和对应测试。评估时请区分页面已接入的功能、需人工启动的脚本和模拟测试结果。离线验证不涉及真实店铺登录、商品发布或线上性能。

在 Windows 上使用 Node.js 24 和 Python 3.12。以下命令从仓库根目录运行，创建独立环境并执行部分离线测试。

~~~powershell
$env:TEMU_UPLOAD = (Resolve-Path .\temu-upload).Path
py -3.12 -m venv .\temu-upload\.venv
.\temu-upload\.venv\Scripts\python.exe -m pip install -r .\temu-upload\requirements.txt
Set-Location .\商品中台初步开发
node --test test-catalog-labels.mjs test-product-monitor.mjs test-store-drafts.mjs test-store-health.mjs test_ledger_routes.mjs
& "$env:TEMU_UPLOAD\.venv\Scripts\python.exe" -B -m unittest test_scene_category test_scene_db test_draft_media test_product_monitor test_store_drafts test_store_health
~~~

若要启动本机界面，在同一终端将 `temu-upload/图库目录.example.txt` 复制为 `图库目录.txt`，写入一个本机可访问的图库绝对路径。然后在中台目录运行 `.\start.ps1`，访问 http://127.0.0.1:8710/ 并创建本机管理员。界面测试 `test_ui.py` 使用临时库和生成的图片，需安装 Chrome。

数据库、店铺登录凭据、采集结果、真实回执、业务工作簿、图库、浏览器配置和证书均由部署环境独立提供。店名、店铺编号、局域网地址与部分示例使用替代值。真实业务联调还需配置本地授权、MySQL、目录及相关依赖。运行写入脚本前请确认目标和参数，部分脚本默认会提交数据。
