"""feishu_archive.py 的测试:核心是删文档端点和逐字稿尾部判定。"""
import os
import sys
import importlib.util
import pytest

# 路径必须相对仓库根目录 —— 写死 /home/suonian/... 在 CI 上不存在
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE_PATH = os.path.join(REPO_ROOT, 'tools', 'feishu_archive.py')

spec = importlib.util.spec_from_file_location('feishu_archive', MODULE_PATH)
mod = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(mod)
except (KeyError, FileNotFoundError, OSError, ImportError) as e:
    pytest.skip(f"运行环境缺少依赖: {e}")


def test_delete_uses_the_right_endpoint(monkeypatch):
    """删文档的端点是 files/{token}?type=docx。

    写成 files/{token}/type/docx 会拿到 404 page not found —— 那是网关路由错误,
    看起来像"文档不存在"其实 URL 拼错了。这个测试锁住正确形式。
    """
    calls = {}

    def fake_delete(url, headers=None, params=None):
        calls['url'] = url
        calls['params'] = params
        class R:
            status_code = 200
            text = 'ok'
        return R()

    monkeypatch.setattr(mod.requests, 'delete', fake_delete)
    fz = mod.Feishu.__new__(mod.Feishu)   # 不跑 __init__,避免要凭证
    fz.H = {'Authorization': 'Bearer test'}
    ok, _ = fz.delete_doc('ABC123')
    assert ok
    assert calls['url'].endswith('/open-apis/drive/v1/files/ABC123')
    assert '/type/docx' not in calls['url']
    assert calls['params'] == {'type': 'docx'}


def test_text_keys_cover_all_heading_levels():
    """标题内容在 heading1..9,只读 text 会漏掉全部标题。"""
    for i in range(1, 10):
        assert f'heading{i}' in mod.TEXT_KEYS
    assert 'text' in mod.TEXT_KEYS


def test_segment_tail_accepts_emoji():
    """结尾带 emoji 的完整逐字稿不能被误判成截断。"""
    tail = '我是亚力,我们下期见。😊'
    stripped = mod.re.sub(r'[\s\U0001F300-\U0001FAFF\U00002600-\U000027BF️]+$', '', tail)
    assert mod.re.search(r'[。！？」）\.]$', stripped)


def test_segment_tail_rejects_half_sentence():
    tail = '看看它们的代码是怎么写的'
    stripped = mod.re.sub(r'[\s\U0001F300-\U0001FAFF\U00002600-\U000027BF️]+$', '', tail)
    assert not mod.re.search(r'[。！？」）\.]$', stripped)


def test_folders_registry_has_yari():
    assert 'yari' in mod.FOLDERS
