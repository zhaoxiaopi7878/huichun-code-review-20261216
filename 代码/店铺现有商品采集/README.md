# 店铺现有商品采集

## 登录并更新全部授权店铺

Windows 上双击 [登录并更新店铺Cookie.cmd](登录并更新店铺Cookie.cmd) 打开账号管理菜单。选择 1 用工具已绑定的 Edge 会话更新店铺，选择 2 在 Edge 中登录并完成验证，选择 3 只查看店铺清单，选择 4 只联网检查会话。账号只有一个时，别名直接回车即可。再次登录可能使其他窗口回到登录页，请避开正在处理商品的时段。

菜单选项 5 使用中国大陆手机号或子账号邮箱加密码登录一次，密码不会回显或保存。脚本自动勾选账号 ID 和店铺名称共享授权、《账号使用须知》和《隐私政策》，仅点击一次「授权登录」。遇到平台验证时在 Edge 里完成，默认等待 300 秒。取消可按 Ctrl+C。

登录成功后，脚本从该账号的 `mallList` 取出授权店铺，逐店选择并检查后台写入的 `mallid`。全部切换后再次查询各店登录状态、商品列表，非空店再核对一条商品的归属。子账号要有相应的商品读取权限。只执行登录脚本不会创建草稿、修改商品或启动采集。

业务入口独立于浏览器扩展。登录维护由本机账号管理工具负责。

全部核验通过后，Windows 用当前用户的 DPAPI 逐店加密登录信息，写入 `%LOCALAPPDATA%\temu-upload\seller-stores.sqlite3`。店铺 ID 是文本主键，每店仅保留当前登录。一次成功的全量更新只影响当前账号，移除该账号已失去授权的店铺。写入失败整批回滚。旧版 `seller-stores.dpapi` 由账号管理工具首次读取时迁移，逐条核对一致后移除旧文件。原来的文本配置和 `cookie_pool.py` 不受影响。不要把密码、会话或数据库发到聊天、共享盘或代码仓库。

以下命令在工作区根目录执行，使用已有的 Python 虚拟环境、Playwright 和本机 Edge。按需要单独执行各条。诊断模式会提交一次真实登录，只显示状态、错误码及脱敏提示，不保存会话。已有异常提示时请先核实账号状态，避免连续尝试。

```powershell
$python = ".\temu-upload\.venv\Scripts\python.exe"
$tools = ".\代码\店铺现有商品采集"
& $python -X utf8 "$tools\login_stores.py"          # 更新本机登录
& $python -X utf8 "$tools\login_stores.py" --list   # 离线查看店铺编号，不显示 Cookie
& $python -X utf8 "$tools\login_stores.py" --diagnose  # 仅在需要排查时使用
```

### 多账号和邮箱验证

在同一 PowerShell 窗口中，沿用上面的 `$python` 和 `$tools`。每个账号取一个固定别名。首次绑定可用以下命令，在工具打开的 Edge 中确认邮箱验证。商品列表加载完成后只关闭本次新开的窗口，回到命令行按回车。若中断，使用同一别名和 `--refresh` 可以继续同步已完成验证的会话。该流程不读取日常 Edge 的用户目录。

```powershell
& $python -X utf8 "$tools\login_stores.py" --account temu01 --bind
& $python -X utf8 "$tools\login_stores.py" --account temu01 --refresh
& $python -X utf8 "$tools\login_stores.py" --account temu01 --check
```

**如需测试已绑定子账号重新登录**，指定 `--account temu01 --sign-in-again`。这会在该账号专属的 Edge 目录中向卖家登录页提交一次邮箱密码。它与复用会话的 `--refresh` 不同，可能触发安全验证或中断其他窗口。若平台拒绝登录，程序保留已保存的文件，原会话是否有效需由平台确认。

**如需后台密码登录**，用 `--account temu01 --remember` 进行一次密码登录，已绑定的邮箱账号可指定 `--account temu01 --sign-in-again --remember`。只有全部核验成功后才加密保存凭据。单独绑定浏览器不会保存密码。`--forget-password --account temu01` 会解除该账号的密码绑定并保留已保存的店铺会话。

每 48 小时的调度入口为下方命令。一次调用只运行一轮，调度由外部任务触发。它对已启用密码登录的账号直接重新登录，不提前检查有效期。出现额外验证或拒绝时会暂停对应账号，其他账号继续。解决问题后手动验证登录再启用。

```powershell
& $python -X utf8 "$tools\login_stores.py" --renew --all
```

**若返回 HTTP 200 和错误码 40002「账号异常，无法登录」**，本次没有登录成功。请停止连续尝试，可在正常的官方登录窗口核对是否需要验证。错误码本身无法证明账号被冻结。如果仍异常，请向卖家支持提供错误码、发生时间和登录入口。

## 从加密店铺数据库读取授权

采集、图片下载、中台类目查询、草稿和正式上架统一使用 `temu_sessions.py`。业务只读当前 Windows 用户的 `%LOCALAPPDATA%\temu-upload\seller-stores.sqlite3`。旧参数 `--saved-login` 仍可使用。业务不执行 `cookie_pool.py`，不读取明文文件、标准输入或 `TEMU_COOKIE`，也不从浏览器获取登录信息。

在工作区根目录运行。将示例店铺 ID 换成本次目标。多店采集默认处理所有已绑定店铺，可加 `--account 账号别名` 缩小范围。单店采集在选择范围内只有一家时才可省略 `--store-id`。

```powershell
$python = ".\temu-upload\.venv\Scripts\python.exe"
$tools = ".\代码\店铺现有商品采集"
& $python -X utf8 "$tools\collect.py" --store-id "<目标店铺ID>" --excel-only
& $python -X utf8 "$tools\collect_stores.py" --excel-only
& $python -X utf8 "$tools\download_images.py" "你的批次目录"
& $python -X utf8 ".\temu-upload\run_drafts.py" --dry-run
```

多店任务只向子进程传递店铺 ID 与账号别名。目标店铺缺失、账号不符或数据库无法读取时，任务报错，不切换至其他店铺。登录被平台拒绝时请先核对账号授权，再启动新的任务。

默认请求体为 `{"page":1,"pageSize":500}`。脚本读取 `result.pageItems` 并与 `result.total` 核对。达到总数后停止，提前遇到空页、重复页或总数变化时中止导出。

默认逐个商品读取详情并提取主图、轮播图、外包装图、SKC 预览图、颜色图和 SKU 图的稳定链接。每条引用保留用途、轮播位置及对应的 SKC 或 SKU ID。采集阶段不请求图片文件，临时签名不写进 Excel。每家店的英文列名 Excel 写入成功后立即调用独立脚本追加到 MySQL；入库失败可用同一份工作簿重试。只需文档时使用 `--excel-only`。

### 白天采集，晚上手动下载

在本目录运行下列命令。最多并发处理三家店铺，每家独立导出和入库。运行时会打印批次目录。

```powershell
py .\collect_stores.py --resume --output-dir ".\采集结果\本次批次"
py .\download_images.py ".\采集结果\本次批次"
```

图片下载可指定单个店铺工作簿，默认核对所有目标店铺的数据库授权。加 `--public-only` 可以只下载公开图片，跳过数据库。需要授权的外包装图会计入待授权数，修复授权后可重跑原批次。

### 中断后续采和补抓

单店和多店从首次启动就写断点。一个目录代表一次全量采集。同一轮中断、限流或详情失败后，在同一目录重跑原命令。以下示例从脚本所在目录执行，路径换成首次运行打印的批次目录。

```powershell
py .\collect.py --store-id "<目标店铺ID>" --resume --output-dir ".\采集结果\本次批次"
py .\collect_stores.py --resume --output-dir ".\采集结果\本次批次"
```

选择对应的单店或多店命令。指定目录后会自动使用该目录的断点。省略目录时，`--resume` 会查找最近一个有匹配店铺断点的默认批次。重新采集最新商品请使用新目录。

每店先读取并核对完整列表，然后固定本轮商品和款式顺序。清单写入前中断，会从第一页重新核对列表。清单写入后中断，续采会检查本地详情，仅请求尚缺或损坏的记录。旧批次首次续采会先建立清单，并复用仍然匹配的旧断点。

在 `checkpoints/<店铺ID>/state/` 下，`listing.json` 是本轮清单，`progress.json` 记录阶段、已保存数和剩余数，`pending.json` 列出已尝试但失败的商品、款式和原因。尚未尝试的记录由清单和已保存的断点确定。网络重试耗尽、商品未找到或详情编号不匹配时，程序继续处理其他记录，最后集中补抓一轮。仍有缺项会返回非零退出码，完整后才按清单顺序生成 Excel 并进入原有入库流程。

卖家接口返回 HTTP 429 时，同批次所有采集进程共享 `checkpoints/rate_limit.json` 中的最早恢复时间。优先按有效的 `Retry-After` 等待；没有有效值时首次等待 1 分钟，第一次恢复仍被限流则等待 5 分钟。触发限流后同批次每次只发一个卖家请求。连续两次恢复仍为 429 时，批次进入暂停状态并返回退出码 75。到提示的时间后在原目录重新运行。登录失效时先更新对应店铺的数据库授权，再续采。

默认图片库是脚本旁的 `采集结果/图片库`。新文件保存在其 `images/<店铺ID>/<商品ID>/` 中。`downloads.sqlite3` 的 `assets` 表按店铺、商品和稳定 URL 记录实际路径与 SHA-256。重复执行时校验文件并仅补缺失、损坏或失败的图片。旧工作簿若记录了可校验的本地文件，则在原位置复用。可用 `--library` 指定共用图片库，`--workers` 控制并发下载数（默认 4）。夜间任务只维护本地图片和下载索引，Excel 和 MySQL 保留采集时的链接记录。

| 子文件夹 | 用途 |
| --- | --- |
| 采集结果 | 默认新建批次子目录，按店铺保存为 `<mallid>.xlsx`。指定 `--output-dir` 时写到该目录。在同目录重采会替换同名工作簿；每个新批次请使用新目录，断点续采使用原目录。 |

即时下载模式从源文件名的第二个下划线后提取名称。例如 `ABC_任意前缀_尺寸图.png` 保存为 `尺寸图.png`。文件扩展名取自实际图片格式。`collectedImages` 按主图1、尺寸图、对比图1、对比图2、主图2、主图3、产品详情图、使用方法图排列，其他名称排在末尾。平台只返回 CDN 编号时，已核对素材复用中文名，其余按首次保存顺序编号。记录中 `imageName` 是名称，`imageOrder` 是排序后去重图片的序号，`saveOrder` 是去重后的首次采集序号。同一文件的多条用途引用共享图片序号。

## Excel 数据结构

工作簿包含以下五张表。所有列名为英文，商品名、规格和图片名保留原文。

| 工作表 | 内容 |
| --- | --- |
| Products | 每条列表记录一行，含店铺、商品、SKC、类目、主图、产地及其省级地区、制造地、库存地区和平台返回的受限站点。 |
| SKUs | 各记录的 SKU、规格、包装长宽高（毫米）、毛重及净重（克）、币种、供应价和缩略图地址。SupplierPriceMinorUnits 保留接口的最小货币单位，例如 CNY 的 3500 表示 35.00 元。 |
| Attributes | 每项已填商品属性单列一行，合并列表与详情中的相同项，保留来源、值、单位及平台编号。 |
| Images | 各图片引用的名称、用途、顺序、来源和规格归属。仅采链接时，FilePath、SHA256、SaveOrder 留空；本地下载结果可在图片库索引中按来源 URL 查询。 |
| RawRecords | 完整采集记录。较长的 JSON 按 PartNumber 分段，同一 RecordNumber 的片段可以按序拼回原文。 |

RecordNumber 关联同一次导出的各张表。商品及店铺 ID 以文本保存。

## 从 Excel 入库

需要恢复旧版即时下载行为时，可运行 `python collect.py --store-id "<目标店铺ID>" --download-images-now --resume --image-workers 4 --output-dir "<原批次目录>"`。每个商品最多同时读取 4 张不同的图片，相同地址只下载一次；保存顺序按平台返回的图片引用确定。默认同时下载数为 1。

新库在 `product_center` 依次执行 `existing_products.sql`、`collected_tables.sql` 和 `catalog.sql`。已有前两组表的旧库只执行 `catalog.sql`。用装有 openpyxl 的 Python 执行
`python import_products.py "<批次目录>/<店铺ID>.xlsx"`。单店与多店采集默认在 Excel 导出成功后调用此入口。

五张表依次是 `collected_products`、`collected_skus`、`collected_attributes`、`collected_images`、`collected_raw_records`。图片表保存用途、顺序、平台地址、哈希和相对路径，图片文件位于对应批次目录。

Excel 导入按 MallId、ProductId、ProductSkcId 判断首次出现的款式。仅对新款式插入主记录及其四张明细表，已经存在的款式保留首次入库值，包括价格、SKU、属性和图片。新批次缺少的旧记录继续保留。每店使用独立锁和事务，校验失败时回滚。旧 JSONL 入口按店铺和商品 ID 向 existing_products 追加首次出现的商品。

明细通过 MallId、ProductId、RecordNumber 关联；同一商品追加款式时，若工作簿记录号已被使用，导入程序会为新款式分配可用记录号，并同步关联其明细。SheetRow 保留来源工作表行号。查询单商品请同时指定 MallId 和 ProductId。原始分段按 RecordNumber、PartNumber 排序后拼接。

## 现有商品库与状态查询

日常查询使用 `product_center.existing_product_catalog`。正式商品每个店铺、商品、款式一行，显示最近的状态快照。草稿按店铺和草稿 ID 一行，正式商品 ID 与平台状态码留空。草稿详情和保存请求在 `existing_product_drafts`，原录入字段通过 archive_item_id 关联 listing_archive_item.id。2026-12-12 的指定批次由 `drafts_20261212.sql` 导入，脚本限定当天下午的 11 个草稿，重复执行不新增，其他批次不会自动归入本次清单。

```sql
SELECT mall_id, draft_id, item_key, product_name, verification_status
FROM product_center.existing_product_catalog WHERE record_type='draft';
SELECT mall_id, status_code, status_name, secondary_name, COUNT(*) AS styles
FROM product_center.existing_product_catalog
GROUP BY mall_id, status_code, status_name, secondary_name;
SELECT * FROM product_center.product_status_dictionary ORDER BY field_name,status_code;
SELECT * FROM product_center.product_status_observed;
```

每次新批次读取列表、countStatus 分组和数量。主状态 skcTopStatus 为 0 未发布到站点、100 在售中、200 已下架/已终止、300 已删除。200 下的 skcSecondaryStatus 为 1 已下架、2 已终止。缺少二级码时，采集器分组查询并校验全部款式归属及数量，无法核实时保留原始值并提示。skcSiteStatus 仅表示是否在售。skcStatus 是独立内部码，不能用它单独判断上架情况。商品列表的中文名称依据 Temu 商品页枚举和中文语言包核实，来源记在字典中。countStatus 返回分组与数量，未提供中文释义的新码先登记并留空，核实后再补名称。product_status_observed 只展示实际出现的组合，各状态的累计款式数不可跨时间直接相加。

新状态随 RawRecords 导入，重复采集保留首次商品资料，独立追加 product_status_history。新批次按清单读取时间记录，北京时间。旧数据缺少该时间时使用原工作簿修改时间，复制旧文件时应保留时间戳。续采复用同批清单，刷新状态请新建批次。product_status_counts 保存每店成功读取的分组统计，有独立时间，不能据此推定单个商品的二级状态。旧批次仅有一家店 12 月 8 日的 15 次完整状态统计，源自 session-add.jsonl 中无筛选的成功响应。12 月 9 至 10 日商品回填使用 collected_raw_records 原始分段，不属于实时查询。

如需停用此次扩展，可恢复旧版采集和导入入口，保留表及历史快照。核验时按店铺、商品、款式关联 collected_products 与 product_status_history，草稿按店铺和草稿 ID 核对归档回执。
