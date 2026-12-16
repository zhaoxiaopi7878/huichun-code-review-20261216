"""使用本机独立的临时 MySQL（仅随机命名的 Windows 共享内存）和模拟店铺。"""
import asyncio
from contextlib import asynccontextmanager, closing, contextmanager, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import draft_ledger as reader
import draft_journal as journal
import draft_batch as runner
import draft_from_hub as hub
import draft_media
from test_draft_batch import Offline, PNG, VALUES

HERE = Path(__file__).resolve().parent


@contextmanager
def isolated(directory):
    # 不读取生产配置，不打开 TCP 监听，不复用系统服务或默认实例。
    db = journal.db
    assert db is reader.db is runner.batch.archive_db
    key = 'ledger_'+uuid4().hex
    base = [shutil.which('mysqld'), '--no-defaults', '--datadir='+str(directory),
            '--skip-networking', '--mysqlx=OFF', '--shared-memory', '--shared-memory-base-name='+key,
            '--innodb-buffer-pool-size=64M', '--skip-log-bin']
    env = dict(os.environ,MYSQL_TEST_LOGIN_FILE=str(directory.parent/'no-credentials'))
    client = [shutil.which('mysql'),'--no-defaults','--protocol=MEMORY','--shared-memory-base-name='+key,
              '-uroot','--default-character-set=utf8mb4','--batch','--raw','--skip-column-names',
              '--binary-mode','--skip-reconnect','--connect-timeout=2']
    def sql(statement, schema=True):
        command = client+(['ledger_test'] if schema else [])
        run = subprocess.run(command,input=statement.encode(),capture_output=True,env=env,timeout=15)
        if run.returncode:
            raise OSError(run.stderr.decode(errors='replace')[:400])
        return run.stdout.decode().rstrip('\r\n')
    subprocess.run(base+['--initialize-insecure'],env=env,check=True,timeout=80,capture_output=True)
    with (directory.parent/'mysqld.log').open('wb') as log:
        server = subprocess.Popen(base+['--console'],env=env,stdout=log,stderr=log)
        try:
            for _ in range(100):
                try:
                    sql('SELECT 1;',False)
                    break
                except OSError:
                    if server.poll() is not None:
                        raise
                    time.sleep(0.1)
            else:
                raise RuntimeError("临时 MySQL 未就绪")
            sql('CREATE DATABASE ledger_test CHARACTER SET utf8mb4;',False)
            sql(db.SCHEMA.read_text(encoding="utf8"))
            sql((HERE/'draft_ledger.sql').read_text(encoding="utf8"))
            with patch.object(db,'execute',side_effect=sql):
                yield sql
        finally:
            if server.poll() is None:
                try:
                    sql('SHUTDOWN;',False)
                    server.wait(timeout=15)
                except (OSError,subprocess.TimeoutExpired):
                    server.terminate()
                    server.wait(timeout=10)


def fixtures(root, shops):
    src = root/'images'
    src.mkdir()
    for n in range(8):
        (src/f'轮播图{n+1}.png').write_bytes(PNG)
    package = root/'外包装图片.jpg'
    package.write_bytes(PNG)
    fields = dict(商品标识="C1",商品图片标识="C1",商品标题="清洁膏",商品描述="仅中台文字",库存=18,
                  类目路径="汽车用品 > 汽车保养 > 外部护理用品 > 抛光研磨材料",
                  类目属性="\n".join(k+"="+v for k,v in VALUES.items()),规格1名称="容量",规格1值="40g",
                  币种="CNY",敏感属性="膏体",件数=1,件数单位码=1,净含量单位码=5,
                  产地国家="CN",产地地区ID=1,合规协议版本="V2.0",合规协议URL="https://example.invalid/a",
                  **{"是否敏感(0/1)":1,"净含量数值(g)":40,"供应商价格(元)":35,"建议售价(USD)":35,
                     "长(mm)":55,"宽(mm)":40,"高(mm)":40,"毛重(g)":45,"净重(g)":40})
    product = dict(code="C1",title="清洁膏",stores=[s['name'] for s in shops],group="C1",photos=8,fields=fields)
    with closing(sqlite3.connect(root/'local.sqlite')) as con:
        con.execute("CREATE TABLE products(id INTEGER PRIMARY KEY,rev INTEGER,data TEXT)")
        con.execute("CREATE TABLE media(id INTEGER PRIMARY KEY,owner INTEGER,path TEXT,bytes BLOB)")
        con.execute('INSERT INTO products VALUES(5,2,?)',(json.dumps(product),))
        con.executemany("INSERT INTO media(owner,path,bytes) VALUES(5,?,?)",[(f.name,PNG) for f in src.iterdir()])
        con.commit()
    return src,package


async def exercise(root, execute):
    stores = [dict(id=str(1000+i),name="店铺"+str(i)) for i in range(4)]
    images,package = fixtures(root,stores)
    digest = hashlib.sha256(PNG).hexdigest()
    jobs = [runner.Job(s["id"],'C1','清洁膏',2,5) for s in stores]
    env = Offline(images,faults={'1002':{'lost-add'},'1003':{'save-fail'}})
    @asynccontextmanager
    async def prepare(job):
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            yield runner.stage(job,Path(tmp),stores,package,digest,sending=True,operator='运营甲')
    async def send():
        return await runner.dispatch(jobs,env.shop,prepare,shop_limit=4,product_limit=1)
    results = await send()
    assert [r['status'] for r in results]==['verified','verified','review','review'],results
    rows = reader.listing(source='hub')
    assert rows['total']==4
    assert reader.listing(status='pending')['total']==2
    assert reader.listing(status='missing')['total']==2
    assert reader.listing(source='history')['total']==0
    assert reader.listing(term="运营甲")['total']==4
    assert reader.listing(term="' OR 1=1 --")['total']==0
    assert execute('SELECT COUNT(*) FROM 已上架商品回执;')=='2'
    assert execute('SELECT COUNT(*) FROM 已上架商品;')=='1'
    assert [r['status'] for r in await send()]==['skipped','skipped','review','review']
    assert reader.listing()['total']==4
    with closing(sqlite3.connect(root/'local.sqlite')) as local:
        local.execute('DELETE FROM products')
        local.execute('DELETE FROM media')
        local.commit()
    for item in rows['rows']:
        d=reader.detail(item['id'])
        assert d['revision']==2 and d['operator']=='运营甲'
        assert d['fields']['库存']==18 and d['fields']['商品描述']=='仅中台文字'
        assert len(d['images'])==9 and reader.detail(item['id'],0)['sha256']==digest
        assert (root/'archive'/digest[:2]/digest).read_bytes()==PNG
        if item['storeId']=='1002':
            assert not d['verified'] and not d['draftId'] and d['events'][0]['response'] is None
        elif item['storeId']=='1003':
            assert not d['verified'] and d['draftId'] and d['events'][-1]['response']['success'] is False
        else:
            assert d['verified'] and d['hasQuery'] and d['verifiedTime'] and d['listingCode']
            assert [e['kind'] for e in d['events']]==['创建草稿','保存商品','回读草稿','保存详情装修','回读草稿']
            assert str(d['events'][0]['response']['result']['productDraftId'])==d['draftId']
            assert all(e['httpStatus']==200 for e in d['events'])
            assert all(e['response']['success'] for e in d['events'][1:])
    # 验证单件脚本的完整调用，认证、网络、图库、中台记录和 MySQL 都来自本次临时环境。
    single = root/'single'
    single.mkdir()
    binding = dict(id='1009',name='单件店铺',alias='模拟')
    src,_ = fixtures(single,[binding])
    (single/'图库目录.txt').write_text(str(single),encoding='utf-8')
    offline = Offline(src)
    async def verified(pw,stack,store,session):
        return await stack.enter_async_context(offline.shop(store))
    @asynccontextmanager
    async def browser():
        yield None
    with (patch.object(hub,'HERE',single),patch.object(hub,'PROJECT',single),patch.object(hub,'REPORTS',single),
          patch.object(hub,'stores',return_value=[binding]),patch.object(hub,'async_playwright',browser),
          patch.object(hub.seller,'load_pool',return_value={'1009':{}}),patch.object(hub.seller,'verified_client',verified)):
        assert (await hub.run('C1','1009'))['mode']=='local-check'
        assert reader.listing()['total']==4
        receipt=await hub.run('C1','1009',send=True)
        info=reader.listing(term=receipt['draft'])['rows'][0]
        assert info['verified'] and info['origin']=='中台单件' and info['operator'].startswith('系统账号 ')
        try:
            await hub.run('C1','1009',send=True)
        except ValueError as error:
            assert '已有回执' in str(error)
        else:
            raise AssertionError('未阻止重复单件草稿')
        assert reader.listing()['total']==5


class TestLedger(unittest.TestCase):
    def test_public(self):
        self.assertEqual(reader.public({'access_token':'x','sourceFolder':'p','ok':[{'password':'s','id':10**18}]}),
                         {'ok':[{'id':str(10**18)}]})
        for v in ('01','0','-1','1 OR 1=1',1):
            with self.assertRaises(ValueError):
                reader.detail(v)

    def test_store_request(self):
        with patch.object(reader, 'read', side_effect=AssertionError('无效查询不得读库')):
            for value in ('', '01', '0', '-1', '1 OR 1=1', '1\n', '２', '1'*65, 1, None, False):
                with self.assertRaises(ValueError):
                    reader.handle({'storeId':value})
            for request in ({}, {'term':'abc'}, {'view':'stores','storeId':'1'},
                            {'id':'1','storeId':'2'}, {'storeId':'1','store_id':'2'}):
                with self.assertRaises(ValueError):
                    reader.handle(request)

    def check_stores(self, sql):
        # 与 1000 同前缀且超过 JS 整数精度，覆盖同名、重命名、无历史及已解绑。
        long_id = '1000'+'9'*60
        bindings = [dict(id='1000',name='同名店铺',alias='仅限内部'),
                    dict(id=long_id,name='同名店铺'),dict(id='1',name='空店铺')]
        records = []
        for day in range(1,22):
            name = '旧名称' if day<20 else ('末次名称' if day==20 else '')
            records.append(f"""(UNHEX(REPLACE(UUID(),'-','')),'{long_id}','{name}','{day}',
                              'C1','清洁膏','001','历史回执','2020-01-{day:02d}','历史档案时间',
                              JSON_OBJECT(),JSON_ARRAY())""")
        sql("""INSERT INTO 草稿上架明细 (投递号,店铺ID,店铺名称,草稿ID,商品标识,商品标题,
                  图片组,来源,记录时间,时间来源,商品快照,图片清单) VALUES """ + ','.join(records) + ';')
        with patch('store_health.stores',return_value=bindings), patch.object(reader,'read',wraps=reader.read) as read:
            summary = reader.handle({'view':'stores'})
            self.assertEqual(read.call_count,1)
        self.assertTrue(summary['bindingsAvailable'])
        by_id = {s['storeId']:s for s in summary['stores']}
        self.assertEqual(len(by_id),7)
        self.assertEqual(len(summary['stores']),7)
        self.assertNotIn('仅限内部',str(summary))
        self.assertEqual(list(by_id)[-2:],[long_id,'1'])
        self.assertEqual(by_id['1'],dict(storeId='1',storeName='空店铺',bound=True,total=0,
                                         verified=0,pending=0,latest=None))
        self.assertEqual(by_id['1000']['storeName'],by_id[long_id]['storeName'])
        self.assertEqual(by_id['1000']['verified'],1)
        self.assertEqual(by_id['1000']['pending'],0)
        self.assertEqual(by_id[long_id]['pending'],21)
        self.assertEqual(by_id[long_id]['latest'],'2020-01-21 00:00:00')
        self.assertFalse(by_id['1001']['bound'])
        self.assertEqual(by_id['1001']['storeName'],'店铺1')
        self.assertEqual(reader.handle({'storeId':'1001'})['total'],1)
        self.assertEqual(reader.handle({'storeId':'1'})['rows'],[])
        self.assertEqual(reader.handle({'storeId':'1000','term':'清洁膏'})['total'],1)
        self.assertEqual(reader.handle({'storeId':'1000','source':'history'})['total'],0)
        self.assertEqual(reader.handle({'storeId':long_id,'status':'verified'})['total'],0)
        request = dict(storeId=long_id,source='history',term='清洁膏',status='pending')
        for page,count in [(1,20),(2,1),(3,20)]:
            result = reader.handle(dict(request,page=page))
            self.assertEqual(result['total'],21)
            self.assertEqual(len(result['rows']),count)
            self.assertTrue(all(r['storeId']==long_id for r in result['rows']))
            self.assertEqual(result['rows'][0]['draftId'],'1' if page==2 else '21')
        # 过期页码回到第一页时仍只显示目标店铺。
        self.assertEqual(reader.handle({'storeId':'1000','page':2})['total'],1)
        with patch('store_health.stores',side_effect=ValueError('绑定库不可用')):
            fallback = reader.handle({'view':'stores'})
        self.assertFalse(fallback['bindingsAvailable'])
        self.assertEqual(len(fallback['stores']),6)
        self.assertEqual(fallback['stores'][-1]['storeName'],'末次名称')

    @unittest.skipUnless(os.name=='nt' and shutil.which('mysqld') and shutil.which('mysql'), '需要 Windows MySQL')
    def test_mysql(self):
        with tempfile.TemporaryDirectory(prefix='isolated-draft-ledger-') as tmp:
            root=Path(tmp)
            def archive(*args):
                return draft_media.archive_media(*args,root=root/'archive')
            with (isolated(root/'db') as sql,patch.object(hub,'REPORTS',root),patch.object(runner,'REPORTS',root),
                  patch.object(hub,'HERE',root),patch.object(journal,'archive_media',side_effect=archive),
                  asyncio.Runner() as loop,
                  patch('socket.socket.connect',side_effect=AssertionError("禁止网络连接")),redirect_stdout(io.StringIO())):
                loop.run(exercise(root,sql))
                self.check_stores(sql)


if __name__=="__main__":
    unittest.main()
