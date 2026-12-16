"""兼容原有草稿命令和模块导入。"""
import sys

from 商品上架草稿箱代码 import save_drafts

if __name__ == "__main__":
    raise SystemExit(save_drafts.main())

sys.modules[__name__] = save_drafts
