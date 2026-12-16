"""手动批量保存 Temu 草稿。直接运行即保存，传 --dry-run 可先做本地预检。"""

import argparse
import asyncio
from contextlib import nullcontext
from pathlib import Path

import batch_upload as batch
from save_drafts import print_brand_notices, read_plans, run

if __package__:
    from . import workbook_history
else:
    import workbook_history


# 手动配置区。相对脚本定位的文件在任何工作目录下都能找到。
HERE = Path(__file__).resolve().parent
# 与汇纯商品中台共用，管理员在「系统设置 → 图片目录」中维护。
IMAGE_ROOT = Path((HERE.parent / "图库目录.txt").read_text(encoding="utf-8-sig").strip())
if not IMAGE_ROOT.is_absolute():
    raise ValueError("图库目录.txt 必须指定绝对路径")
WORKBOOK_PATH = IMAGE_ROOT / "上架入参表.xlsx"
RECEIPT_DIR = HERE.parent / "草稿回执"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="检查商品、共享图片和数据库授权店铺匹配，不请求 Temu")
    parser.add_argument("--saved-login", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--account", help="限定本机授权账号别名")
    args = parser.parse_args(argv)
    brand_notices = []
    try:
        batch.check_link(WORKBOOK_PATH)
        history = batch.children_path(IMAGE_ROOT.resolve(), workbook_history.HISTORY_DIR)
        with nullcontext() if args.dry_run else batch.batch_lock(history):
            if not args.dry_run:
                workbook_history.resume_pending(WORKBOOK_PATH, history)
            if not WORKBOOK_PATH.exists():
                print(f"没有待处理的入参表：{WORKBOOK_PATH}")
                return 0
            original = WORKBOOK_PATH.read_bytes()
            plans = read_plans(WORKBOOK_PATH.parent, book_name=WORKBOOK_PATH.name, original=original)
            if not plans:
                print(f"没有已分配店铺的商品。请在 {WORKBOOK_PATH} 填写商品图片标识和店铺ID。")
                return 0
            if any(plan.group.casefold() == history.name.casefold() for plan in plans):
                raise ValueError(f"商品图片标识不能使用归档目录名「{history.name}」")
            if not args.dry_run:
                batch.ensure_same_book(WORKBOOK_PATH, original)
            verified = []
            status = asyncio.run(run(WORKBOOK_PATH.parent, plans, account=args.account,
                                     image_root=IMAGE_ROOT, reports=RECEIPT_DIR,
                                     preview=args.dry_run, verified=verified, brand_notices=brand_notices))
            if not args.dry_run:
                original = batch.write_brand_lines(WORKBOOK_PATH, original, plans)
            if not args.dry_run and status == 0:
                if len(verified) != sum(len(plan.stores) for plan in plans):
                    raise ValueError("已核验的逐店记录数与入参表不一致，保留原表")
                workbook_history.record_and_move(WORKBOOK_PATH, history, RECEIPT_DIR, original, verified)
            return status
    except (OSError, ValueError) as exc:
        parser.exit(1, f"草稿批次无法运行：{exc}\n")
    finally:
        print_brand_notices(brand_notices)


if __name__ == "__main__":
    raise SystemExit(main())
