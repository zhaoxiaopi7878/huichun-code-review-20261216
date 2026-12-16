"""原命令行入口，实际代码位于草稿上架目录。"""
import sys

from 商品上架草稿箱代码 import run_drafts

if __name__ == "__main__":
    raise SystemExit(run_drafts.main())

sys.modules[__name__] = run_drafts
