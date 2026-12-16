"""兼容原有批量上架模块导入。"""
import sys

from 商品上架草稿箱代码 import batch_upload

sys.modules[__name__] = batch_upload
