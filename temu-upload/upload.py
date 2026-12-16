"""兼容原有上架命令和模块导入。"""
import asyncio
import sys

from 商品上架草稿箱代码 import upload

if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(upload.main()))
    except (OSError, ValueError, ImportError) as error:
        sys.exit(str(error))

sys.modules[__name__] = upload
