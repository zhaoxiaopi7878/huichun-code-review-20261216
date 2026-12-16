"""登录 Temu 中国区商家中心，核验账号下所有店铺并加密保存会话。"""
import argparse
import json
import re
import sys
import time
import uuid
from getpass import getpass
from http.client import IncompleteRead
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from collect import LoginExpired, ORIGIN, URL, StopRedirect, read_seller_json, seller_headers
from collection_state import file_lock
from seller_edge import open_account, profile_path
from temu_sessions import accounts, check_alias, forget_password, pool_path, registered_login, save_account

GOODS = ORIGIN + "/goods/list"
LOGIN = "https://seller.kuajingmaihuo.com/settle/seller-login"
DIRECT_LOGIN = "https://seller.kuajingmaihuo.com/login"
DIRECT_TERMS = re.compile(r"^我已阅读并同意\s*《账号使用须知》\s*《隐私政策》$")
ACCOUNT = ORIGIN + "/api/seller/auth/userInfo"
DETAIL = ORIGIN + "/visage-agent-seller/product/query"
TERMS = re.compile(r"^您授权您的账号ID和店铺名称在卖家中心各板块共享，并已阅读并同意\s*《账号使用须知》\s*《隐私政策》$")


class LoginError(Exception):
    """只显示不包含登录数据的提示。"""


class NeedsLogin(LoginError):
    """仅在有明确的会话失效证据时才允许重新认证。"""


class NeedsUser(LoginError):
    """交互验证、授权或账号限制，不能通过反复提交解决。"""


class VerificationError(LoginError):
    """供本机管理界面区分临时故障、权限拒绝和授权变化。"""

    def __init__(self, state, message):
        super().__init__(message)
        self.state = state


def safe_hint(message):
    """错误提示只保留中文和标点，去除网址、邮箱、号码、令牌等。"""
    if not isinstance(message, str):
        return ""
    message = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+", "", message, flags=re.ASCII)
    return re.sub(r"[^\u4e00-\u9fff，。！？、：；（）《》 ]", "", message).strip()[:120]


REJECTED = re.compile(
    r"(?:密码|账号|帐号|账户|登陆|登录|邮箱|环境).{0,15}(?:异常|错误|不正确|不存在|锁定|冻结|停用|禁用|限制|不匹配|风险)"
    r"|登录失败|登陆失败|次数过多|操作频繁|稍后再试|暂无法登录|暂时无法登录")
ACCOUNT_BLOCK = ("Temu 返回 40002「账号异常，无法登录」。已停止，请让主账号核对子账号状态，"
                 "如仍异常，请向卖家支持提供该错误码和登录时间。")


class LoginFeedback:
    """在提交前注册。只保留错误摘要，不记录原始请求、响应、标头或地址。"""

    def __init__(self, background=False):
        self.rejection = ""
        self.seen = set()
        self.background = background
        self.accepted = False

    def observe(self, response):
        url = urlsplit(response.url)
        if (url.scheme != "https" or url.netloc not in ("seller.kuajingmaihuo.com", "agentseller.temu.com")
                or response.request.resource_type not in ("xhr", "fetch")
                or not re.search("login|sign[-_]?in", url.path, re.I)):
            return
        try:
            obj = response.json()
        except Exception:
            obj = {}
        if not isinstance(obj, dict):
            return
        hint = next((safe_hint(obj[key]) for key in (
            "errorMsg", "error_msg", "errorMessage", "error_message", "message", "msg"
        ) if obj.get(key)), "")
        code = next((str(obj[k]) for k in ("errorCode", "error_code", "code") if k in obj), "")
        code = code if re.fullmatch(r"-?[0-9]{1,10}", code) else "无"
        detail = f"登录响应 HTTP {response.status}，错误码 {code}，提示 {hint or '无中文提示'}"
        if detail not in self.seen:
            self.seen.add(detail)
            print(detail, flush=True)
        if code == "40002":
            self.rejection = ACCOUNT_BLOCK
        elif not self.rejection and (REJECTED.search(hint) or response.status == 429):
            self.rejection = "平台已拒绝本次登录，未自动重试。"
        elif (url.netloc == "seller.kuajingmaihuo.com" and obj.get("success") is True
              and response.request.method == "POST" and response.status == 200):
            self.accepted = True

    def check(self, page):
        if self.rejection:
            raise NeedsUser(self.rejection)
        if page.url.split("?")[0] in (LOGIN, DIRECT_LOGIN):
            if self.background and page.get_by_text(re.compile(
                    r"账号安全验证|请验证登录|滑动验证|拖动滑块|发送验证码|请输入验证码|请完成验证")).first.is_visible():
                raise NeedsUser("Temu 要求安全验证。请在本机使用 --bind 完成验证后再继续。")
            error = page.get_by_text(REJECTED).first
            if error.is_visible():
                if self.rejection:
                    raise NeedsUser(self.rejection)
                raise NeedsUser(f"登录页提示 {safe_hint(error.inner_text(timeout=1000))}。未自动重试。")


def diagnose(context, feedback):
    # 此模式不调用 cookies()，不查询账号、商品或店铺。
    end = time.monotonic() + 25
    while time.monotonic() < end:
        for page in reversed(context.pages):
            feedback.check(page)
            if page.url.startswith(ORIGIN + "/") and not urlsplit(page.url).path.startswith("/auth/"):
                print("已跳转至商家中心，诊断模式到此结束，未读取店铺信息。")
                return
        time.sleep(0.25)
    raise LoginError("诊断已结束，未确认进入商家中心。")


def open_form(context, email):
    from playwright.sync_api import TimeoutError as PageTimeout

    page = context.new_page()
    for attempt in range(3):
        page.goto(GOODS, wait_until="domcontentloaded", timeout=60000)
        if not page.url.startswith(ORIGIN + "/auth/"):
            break
        try:
            page.get_by_text("中国地区", exact=True).wait_for(timeout=18000)
            break
        except PageTimeout:
            if attempt == 2:
                raise
            print("商家中心入口暂未加载，正在重新打开登录页…", flush=True)
    if page.url.startswith(ORIGIN + "/auth/"):
        with context.expect_page(timeout=20000) as popup:
            page.get_by_text("商家中心", exact=True).last.click()
        page = popup.value
    page.wait_for_url(lambda url: url.split("?")[0] == LOGIN, timeout=45000,
                      wait_until="domcontentloaded")
    page.bring_to_front()
    if email:
        page.get_by_text("邮箱登录", exact=True).click(timeout=30000)
    field = page.get_by_placeholder("仅支持子账号邮箱登录" if email else "手机号码", exact=True)
    field.wait_for(timeout=20000)
    password = page.get_by_placeholder("密码", exact=True)
    password.wait_for(timeout=10000)
    return page, field, password


def authorize(page):
    if page.url.split("?")[0] != LOGIN:
        raise LoginError("登录地址变化，已停止填写。")
    terms = page.get_by_role("checkbox", name=TERMS)
    if terms.count() != 1:
        raise LoginError("授权条款与已确认的内容不一致，请检查登录页。")
    if not terms.is_checked():
        # 站点用自定义外观覆盖了原生 checkbox，点击同一行的可见文字。
        page.get_by_text("您授权您的账号ID和店铺名称在卖家中心各板块共享，并已阅读并同意",
                         exact=True).click(timeout=5000)
    if not terms.is_checked() or page.url.split("?")[0] != LOGIN:
        raise LoginError("无法确认授权状态，已停止提交。")


def submit(page, field, password, account, secret):
    if page.url.split("?")[0] != LOGIN:
        raise LoginError("登录地址变化，已停止填写。")
    field.fill(account)
    if page.url.split("?")[0] != LOGIN:
        raise LoginError("登录地址变化，已停止填写。")
    password.fill(secret)
    if field.input_value() != account or password.input_value() != secret:
        raise LoginError("账号或密码未被完整填入，已停止提交。")
    if not page.get_by_role("checkbox", name=TERMS).is_checked() or page.url.split("?")[0] != LOGIN:
        raise LoginError("授权状态发生变化，已停止提交。")
    page.get_by_role("button", name="授权登录", exact=True).click(timeout=15000)


def current_mall(context):
    ids = [item["value"] for item in context.cookies([URL]) if item["name"] == "mallid"]
    if len(ids) == 1 and re.fullmatch(r"[1-9][0-9]*", ids[0]):
        return ids[0]
    return None


def wait_for_store(context, timeout, target=None, feedback=None):
    end = time.monotonic() + timeout
    warned = False
    while time.monotonic() < end:
        pages = context.pages
        if not pages:
            raise LoginError("浏览器已关闭。")
        mall = current_mall(context)
        for page in reversed(pages):
            url = page.url
            if (mall and (target is None or target == mall) and url.startswith(ORIGIN + "/")
                    and not urlsplit(url).path.startswith("/auth/")):
                return page, mall
            if feedback:
                feedback.check(page)
        if not warned and end - time.monotonic() < timeout - 12:
            print("请查看 Edge，如有安全验证或选择店铺提示，请在网页上完成。", flush=True)
            warned = True
        time.sleep(0.5)
    raise LoginError(f"未等到店铺 {target} 切换成功。" if target else "等待登录超时，请检查页面提示。")


def store_cookie(context, mall):
    # 只取本次临时窗口中会发送给卖家商品接口的 Cookie。
    items = context.cookies([URL])
    if [item["value"] for item in items if item["name"] == "mallid"] != [mall]:
        raise LoginError(f"店铺 {mall} 的会话没有匹配，已停止。")
    return "; ".join(item["name"] + "=" + item["value"] for item in items)


def result(cookie, url, body, **request_options):
    if url not in (ACCOUNT, URL, DETAIL):
        raise LoginError("仅允许调用指定的只读接口。")
    headers = seller_headers(cookie)
    headers.pop("anti-content", None)
    req = Request(url, data=json.dumps(body).encode(), headers=headers)
    try:
        data = read_seller_json(build_opener(StopRedirect()), req, **request_options)
    except LoginExpired:
        raise NeedsLogin("卖家后台确认登录已过期。") from None
    except HTTPError as exc:
        exc.close()
        state = {403: "denied", 429: "limited"}.get(exc.code, "unavailable")
        raise VerificationError(state, f"店铺 {headers['mallid']} 只读核验返回 HTTP {exc.code}，请检查权限或稍后重试。") from None
    except (OSError, IncompleteRead):
        raise VerificationError("network", f"店铺 {headers['mallid']} 核验失败，请检查网络。") from None
    except ValueError:
        raise LoginError(f"店铺 {headers['mallid']} 核验响应异常。") from None
    if (not isinstance(data, dict) or data.get("success") is not True
            or not isinstance(data.get("result"), dict)):
        raise LoginError(f"店铺 {headers['mallid']} 未通过 {urlsplit(url).path} 核验，请检查子账号权限。")
    return data["result"]


def identity(cookie, metadata=None, **request_options):
    info = result(cookie, ACCOUNT, {}, **request_options)
    rows = info.get("mallList")
    if not isinstance(rows, list) or not rows:
        raise LoginError("平台没有返回该账号可访问的店铺。")
    ids = [str(row.get("mallId")) for row in rows if isinstance(row, dict)]
    if (len(set(ids)) != len(rows)
            or not all(re.fullmatch(r"[1-9][0-9]*", store) for store in ids)):
        raise LoginError("店铺清单含缺失或重复的编号。")
    owner = str(info.get("accountId") or info.get("userId") or "")
    if metadata is not None:
        metadata["owner"] = owner
        metadata["names"] = {
            str(row["mallId"]): "".join(c for c in str(row.get("mallName") or "") if c.isprintable())[:96]
            for row in rows}
    return owner, ids


def verify_store(cookie, mall, account, stores):
    owner, ids = identity(cookie)
    if owner != account or set(ids) != set(stores) or mall not in ids:
        raise VerificationError("changed", "核验时账号或授权店铺清单发生变化。")
    listing = result(cookie, URL, {"page": 1, "pageSize": 1})
    rows = listing.get("pageItems")
    if not isinstance(rows, list) or (not rows and str(listing.get("total")) != "0"):
        raise LoginError(f"店铺 {mall} 的商品列表不完整。")
    if not rows:
        return "空店，清单和列表已核对"
    row = rows[0]
    if not isinstance(row, dict) or not row.get("productId") or str(row.get("mallId", mall)) != mall:
        raise VerificationError("changed", f"店铺 {mall} 的商品列表不匹配。")
    sample = result(cookie, DETAIL, {"productId": row["productId"], "productEditTaskUid": ""})
    if str(sample.get("supplierId")) != mall:
        raise VerificationError("changed", f"商品所属店铺与 {mall} 不一致。")
    return "商品归属已核对"


def collect_sessions(context, page, current, metadata=None, expected_owner=""):
    account, stores = identity(store_cookie(context, current), metadata)
    if expected_owner and account != expected_owner:
        raise LoginError("当前登录与本地账号绑定不一致，未开始切店。")
    if current not in stores:
        raise LoginError("当前店铺不在本次登录的授权清单中。")
    print(f"已登录，共 {len(stores)} 家店铺。", flush=True)
    pool = {}
    for mall in [current] + [item for item in stores if item != current]:
        if mall != current:
            print(f"正在切换至 {mall}…", flush=True)
            # 仅设置账号清单内的选店偏好。刷新后由卖家后台读取偏好并签发实际会话。
            if not page.evaluate("""([origin, id]) => {
                if (location.origin !== origin) return false;
                localStorage.setItem('agentseller-mall-info-id', id);
                return true;
            }""", [ORIGIN, mall]):
                raise LoginError("已离开商家中心，停止切店。")
            page.goto(GOODS, wait_until="domcontentloaded", timeout=60000)
            page, current = wait_for_store(context, 60, mall)
        pool[mall] = store_cookie(context, mall)
    # 最后一次切店完成后再核验全部会话，避免保存已被后一次切换作废的状态。
    for index, (mall, cookie) in enumerate(pool.items(), 1):
        status = verify_store(cookie, mall, account, stores)
        print(f"[{index}/{len(pool)}] {mall}  {status}", flush=True)
    return pool


def login(timeout, diagnostic=False, metadata=None, expected_owner="", credentials=None,
          background=False, remember=False):
    from playwright.sync_api import Error, sync_playwright

    if credentials is None:
        if not sys.stdin.isatty():
            raise LoginError("请在交互式终端运行，避免通过文件传入密码。")
        account = input("请输入中国大陆手机号或子账号邮箱：").strip()
    else:
        account = credentials[0]
    if not re.fullmatch(r"(?:1[0-9]{10}|[^\s@]+@[^\s@]+\.[^\s@]+)", account):
        raise LoginError("账号格式不正确。")
    print("提交时将勾选账号 ID 和店铺名称共享授权、《账号使用须知》和《隐私政策》。", flush=True)
    secret = credentials[1] if credentials else getpass("请输入密码（不显示，直接回车可取消）：")
    if not secret:
        raise LoginError("已取消登录。")
    print("正在后台启动本机 Edge…" if background else "正在打开独立的 Edge 登录窗口…", flush=True)
    stage = "启动 Edge"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=background)
            try:
                context = browser.new_context(locale="zh-CN", no_viewport=True, accept_downloads=False)
                stage = "打开中国区账号登录页"
                form = open_form(context, "@" in account)
                stage = "确认登录授权"
                authorize(form[0])
                print("已核对授权条款并勾选。", flush=True)
                stage = "填写账号并授权登录"
                feedback = LoginFeedback(background)
                observe = feedback.observe
                context.on("response", observe)
                try:
                    submit(*form, account, secret)
                    if remember and metadata is not None:
                        metadata["remember"] = [account, secret]
                finally:
                    del secret
                print("已提交一次登录请求，等待平台确认…", flush=True)
                stage = "等待登录完成"
                if diagnostic:
                    return diagnose(context, feedback)
                page, current = wait_for_store(context, min(timeout, 55) if background else timeout,
                                               feedback=feedback)
                context.remove_listener("response", observe)
                stage = "切换和核验店铺"
                return collect_sessions(context, page, current, metadata, expected_owner)
            finally:
                browser.close()
    except Error:
        # Playwright 可能在异常中包含控件值或请求头，因此不打印原文。
        raise LoginError(f"{stage}时未能完成，请检查网络、Edge 和网页提示。") from None


def sync_profile(profile, metadata, owner, timeout):
    """只复用本工具创建的账户目录，出站请求仍由本机 Edge 处理。"""
    from playwright.sync_api import Error, sync_playwright

    try:
        with sync_playwright() as pw:
            context = pw.chromium.launch_persistent_context(
                str(profile_path(profile)), channel="msedge", headless=True,
                locale="zh-CN", accept_downloads=False)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(GOODS, wait_until="domcontentloaded", timeout=60000)
                if page.url.startswith(ORIGIN + "/auth/") or page.url.split("?")[0] == LOGIN:
                    raise NeedsLogin("此账号目录没有有效登录，请使用 --bind 完成邮箱或手机验证。")
                if not page.url.startswith(ORIGIN + "/"):
                    raise NeedsUser("未到达商家中心，需在账号窗口确认。")
                page, current = wait_for_store(context, min(timeout, 50))
                return collect_sessions(context, page, current, metadata, owner)
            finally:
                context.close()
    except Error:
        raise LoginError("无法复用账号目录。请确认该账号的 Edge 窗口已关闭，网络正常。") from None


def sign_in_again(entry, metadata, timeout, credentials=None, remember=False):
    """在本工具已绑定的账户环境中，要求卖家登录页实际提交一次密码。"""
    from playwright.sync_api import Error, sync_playwright

    if not entry.get("profile") or not entry.get("owner"):
        raise LoginError("请先完成账号目录绑定。")
    if credentials is None:
        if not sys.stdin.isatty():
            raise LoginError("请使用本机交互终端。")
        credentials = (input("子账号邮箱：").strip(), getpass("登录密码（隐藏输入）："))
    account, password = credentials
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", account) or not password:
        raise LoginError("请填写已绑定的子账号邮箱和密码。")
    step = "打开已绑定的 Edge"
    try:
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                str(profile_path(entry["profile"])), channel="msedge", headless=True,
                locale="zh-CN", accept_downloads=False)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                step = "加载卖家登录入口"
                page.goto(DIRECT_LOGIN, wait_until="domcontentloaded", timeout=60000)
                page.get_by_text("邮箱登录", exact=True).click(timeout=30000)
                field = page.get_by_placeholder("仅支持子账号邮箱登录", exact=True)
                field.wait_for(timeout=10000)
                secret = page.get_by_placeholder("请输入密码", exact=True)
                terms = page.get_by_role("checkbox", name=DIRECT_TERMS)
                if page.url.split("?")[0] != DIRECT_LOGIN or terms.count() != 1:
                    raise LoginError("卖家登录地址或条款发生变化，未提交。")
                step = "核对授权条款和登录表单"
                if not terms.is_checked():
                    terms.locator("..").click(timeout=5000)
                if not terms.is_checked() or page.url.split("?")[0] != DIRECT_LOGIN:
                    raise LoginError("授权状态未确认，未提交。")
                field.fill(account)
                if page.url.split("?")[0] != DIRECT_LOGIN:
                    raise LoginError("登录地址变化，已停止。")
                secret.fill(password)
                if (field.input_value() != account or secret.input_value() != password
                        or page.url.split("?")[0] != DIRECT_LOGIN or not terms.is_checked()):
                    raise LoginError("登录信息未核对通过，未提交。")
                feedback = LoginFeedback(background=True)
                observe = feedback.observe
                ctx.on("response", observe)
                step = "提交密码并等待验证"
                page.get_by_role("button", name="登录", exact=True).click(timeout=15000)
                print("已提交一次密码登录。", flush=True)
                end = time.monotonic() + min(45, timeout)
                while time.monotonic() < end:
                    feedback.check(page)
                    if feedback.accepted and page.url.split("?")[0] != DIRECT_LOGIN:
                        break
                    page.wait_for_timeout(300)
                else:
                    raise LoginError("未同时确认密码登录成功和页面跳转，未更新登录文件。")
                ctx.remove_listener("response", observe)
                print("密码登录成功，未出现额外验证，开始核对商家中心。", flush=True)
                step = "核对账号及各店会话"
                page.goto(GOODS, wait_until="domcontentloaded", timeout=60000)
                if page.url.startswith(ORIGIN + "/auth/"):
                    raise NeedsUser("卖家登录成功，但商家中心仍要求单独授权。")
                page, mall = wait_for_store(ctx, min(50, timeout))
                pool = collect_sessions(ctx, page, mall, metadata, entry["owner"])
                if remember:
                    metadata["remember"] = list(credentials)
                return pool
            finally:
                ctx.close()
    except Error:
        raise LoginError(f"{step}时未能完成，未自动重试。") from None


def check_online(record):
    stores = list(record["pool"])
    for mall, cookie in record["pool"].items():
        owner, ids = identity(cookie)
        if record.get("owner") and owner != record["owner"]:
            raise NeedsUser("账号身份已改变，停止使用旧会话。")
        if set(ids) != set(stores) or mall not in ids:
            raise NeedsUser("平台授权店铺范围有变，请手动重新绑定。")
    print(f"线上账号和 {len(stores)} 家店铺的授权清单均有效。", flush=True)


def verify_bound_store(mall, version):
    """仅核对已绑定店铺的登录身份与该店授权，完整商品归属核验仍在绑定和业务流程中执行。"""
    from temu_sessions import _business_db, _read_accounts

    with _business_db() as db:
        row = db.execute("SELECT alias, updated_at FROM store_sessions WHERE mall_id=?", (mall,)).fetchone()
        if not row or row[1] != version:
            return "stale"
        alias = row[0]
        record = _read_accounts(db, account=alias, targets={mall}).get(alias)
        if not record or not record.get("owner"):
            return "unbound"
    # 网络请求期间不占用授权库的读锁。
    try:
        owner, stores = identity(record["pool"][mall], timeout=6, attempts=1)
        return "valid" if owner == record["owner"] and mall in stores else "changed"
    except NeedsLogin:
        return "expired"
    except VerificationError as exc:
        return exc.state
    except LoginError:
        return "unavailable"


def record_status(alias, record):
    names = record.get("names", {})
    print(f"[{alias}] {len(record['pool'])} 家，保存于 {record.get('updated') or '未知'}，"
          f"后台密码登录{'已开启' if record.get('login') else '未开启'}")
    for store in record["pool"]:
        print(f"  {store}  {names.get(store, '')}")


def manage(alias, args):
    check_alias(alias)
    root = pool_path().parent
    with file_lock(root / ("account-" + alias + ".lock"), wait=False):
        entry = accounts().get(alias, {})
        profile = entry.get("profile", "")
        pending = root / ("account-" + alias + ".binding")
        if not profile and pending.is_file():
            profile = pending.read_text(encoding="ascii").strip()
        owner = entry.get("owner", "")
        metadata = {}
        pause = root / ("account-" + alias + ".attention")
        if args.forget_password:
            forget_password(alias)
            print(f"{alias} 已解除密码绑定，原有会话保留。")
            return
        if args.check:
            if not entry:
                raise LoginError("尚未绑定该账号。")
            check_online(entry)
            return
        if args.renew:
            # 由外部调度器每 48 小时触发一次。直接进行一次新的密码登录，不访问旧会话。
            if not entry or not entry.get("login"):
                if args.all:
                    print("未开启密码登录，跳过。")
                    return
                raise NeedsUser("需要先用 --remember 完成授权。")
            if pause.exists():
                raise NeedsUser("上次登录需要处理，已暂停。请手动完成登录验证。")
            credentials = registered_login(entry)
            pause.touch(exist_ok=False)
            if profile and "@" in credentials[0]:
                pool = sign_in_again(entry, metadata, args.timeout, credentials)
            else:
                pool = login(args.timeout, metadata=metadata, expected_owner=owner,
                             credentials=credentials, background=True)
        elif args.sign_in_again:
            pool = sign_in_again(entry, metadata, args.timeout, remember=args.remember)
        elif args.bind:
            profile = profile or uuid.uuid4().hex
            pending.write_text(profile, encoding="ascii")
            if getattr(args, "wait_close", False):
                open_account(profile, wait_close=True)
            else:
                open_account(profile)
            pool = sync_profile(profile, metadata, owner, args.timeout)
        elif args.refresh:
            if not profile:
                raise NeedsLogin("本账号没有绑定的 Edge 会话。")
            pool = sync_profile(profile, metadata, owner, args.timeout)
        else:
            pool = login(args.timeout, metadata=metadata, expected_owner=owner,
                         background=args.background, remember=args.remember)
            if not args.remember:
                metadata["remember"] = False
        save_account(alias, pool, profile=profile, expected=entry.get("updated", ""), **metadata)
        pending.unlink(missing_ok=True)
        pause.unlink(missing_ok=True)
        print(f"[{alias}] 线上核验完成，已加密保存 {len(pool)} 家店铺的登录。")


def choose_action(args):
    directory = accounts()
    print("Temu 店铺登录管理")
    for key, record in directory.items():
        print(f"  {key}  {len(record['pool'])} 家店铺")
    print("1  复用已验证的 Edge 会话，更新店铺 Cookie")
    print("2  绑定账号或在 Edge 完成安全验证")
    print("3  查看已保存的店铺清单，不联网")
    print("4  仅联网检查已保存的会话")
    print("5  用账号密码登录一次，不保存密码")
    print("0  退出")
    choice = input("请选择操作：").strip()
    if choice in ("0", ""):
        return False
    if choice == "3":
        args.list = True
        return True
    if choice not in ("1", "2", "4", "5"):
        raise ValueError("没有此操作。")
    default = next(iter(directory)) if len(directory) == 1 else ""
    prompt = f"账号别名（回车选 {default}）：" if default else "请输入账号别名："
    args.account = check_alias(input(prompt).strip() or default)
    args.refresh = choice == "1"
    args.bind = choice == "2"
    args.check = choice == "4"
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--menu", action="store_true", help="打开本机账号管理菜单")
    mode.add_argument("--list", action="store_true", help="仅列出本机已保存的店铺编号，不联网")
    mode.add_argument("--diagnose", action="store_true", help="只检查一次登录响应，不读取店铺或保存 Cookie")
    mode.add_argument("--bind", action="store_true", help="在此账号自己的本机 Edge 窗口完成首次授权或人工验证")
    mode.add_argument("--check", action="store_true", help="只读联网核对登录状态和店铺授权")
    mode.add_argument("--renew", action="store_true", help="直接用已授权的账号密码后台登录一次并更新所有店铺")
    mode.add_argument("--sign-in-again", action="store_true", help="在已绑定的账号目录中重新提交一次子账号邮箱密码")
    mode.add_argument("--refresh", action="store_true", help="立即从本工具的账号目录重新同步各店会话")
    mode.add_argument("--forget-password", action="store_true", help="取消此账号的自动密码登录")
    parser.add_argument("--account", type=check_alias, help="本机账号别名，默认 default")
    parser.add_argument("--all", action="store_true", help="依次处理所有已绑定的账号")
    parser.add_argument("--background", action="store_true", help="首次密码登录时使用无界面的本机 Edge")
    parser.add_argument("--remember", action="store_true", help="仅成功验证后将密码加密绑定到该账号，用于过期后自动登录")
    parser.add_argument("--timeout", type=int, default=300, help="等待登录及安全验证的秒数，默认 300")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout 必须为正数")
    if args.all and (args.account or not (args.renew or args.check or args.list)):
        parser.error("--all 仅用于 --renew、--check 或 --list，不能同时指定别名")
    if (args.remember or args.background) and any((args.menu, args.bind, args.check, args.renew, args.list,
                                                   args.forget_password, args.refresh, args.diagnose)):
        parser.error("--remember 和 --background 只适用于首次账号密码登录")
    try:
        if args.menu and not choose_action(args):
            return 0
        if args.list:
            directory = accounts()
            print("本机已保存的账号（未联网检查有效期）")
            for key, record in directory.items():
                if not args.account or key == args.account:
                    record_status(key, record)
            return 0
        if args.diagnose:
            login(args.timeout, True)
            return 0
        aliases = list(accounts()) if args.all else [args.account or "default"]
        if not aliases:
            raise LoginError("尚无授权账号，请先完成一次绑定。")
        failed = 0
        for alias in aliases:
            print(f"正在处理 [{alias}]", flush=True)
            try:
                manage(alias, args)
            except (ValueError, LoginError, OSError) as exc:
                hint = str(exc) if isinstance(exc, (LoginError, ValueError)) else "文件或网络不可用"
                print(f"[{alias}] {hint} 未替换此账号的会话。", file=sys.stderr)
                failed = max(failed, 2 if isinstance(exc, (NeedsUser, NeedsLogin)) else 1)
        return failed
    except (KeyboardInterrupt, EOFError):
        message = "已取消登录。"
    except (ValueError, LoginError) as exc:
        message = str(exc)
    except ImportError:
        message = "缺少依赖，请使用工作区 temu-upload 下的 .venv 运行。"
    except Exception as exc:
        message = f"操作失败（{type(exc).__name__}）。"
    print(f"{message} 未更新登录文件。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
