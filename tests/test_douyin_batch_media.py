"""douyin_batch_media 的笔记生成守卫测试。

覆盖三个真实踩过的坑:
1. strip_think: MiniMax-M3 推理被 max_tokens 截断时 </think> 不闭合,
   整段推理会被当成笔记正文,真正的笔记全部丢失。
2. transcript_complete: 笔记总长度够、但逐字稿段只覆盖一半且尾部截断,
   必须能识别出来。
3. transcript_complete: 健康值(覆盖率 1.02~1.15 + 句末标点)应通过。
"""
import re
import sys
import importlib.util
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def _load_module():
    """加载 tools/douyin_batch_media.py。

    该模块在 import 时会读 /home/suonian/.hermes/.env、建目录、并 import
    openai。测试环境可能缺依赖,缺了就 skip 而不是 error。
    """
    spec = importlib.util.spec_from_file_location(
        "douyin_batch_media", TOOLS / "douyin_batch_media.py")
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except (KeyError, FileNotFoundError, OSError, ImportError) as e:
        pytest.skip(f"运行环境缺少依赖: {e}")
    return mod


@pytest.fixture(scope="module")
def mod():
    return _load_module()


# ---------- strip_think ----------

def test_strip_think_removes_closed_block(mod):
    raw = "<think>推理内容</think>\n\n## 核心信息\n正文"
    assert mod.strip_think(raw).startswith("## 核心信息")
    assert "推理内容" not in mod.strip_think(raw)


def test_strip_think_handles_unclosed_block(mod):
    """<think> 未闭合(被 max_tokens 截断)时,必须跳过推理取正文。

    这是历史上产出"269 字符空文档"的根因:整段 9 万字符的推理
    被当成笔记,真正的笔记(在推理之后)全部丢失。
    """
    raw = "<think>" + ("推理推理推理" * 5000) + "\n\n## 核心信息\n真正的正文在这里"
    out = mod.strip_think(raw)
    assert out.startswith("## 核心信息")
    assert "真正的正文在这里" in out
    assert len(out) < 200, "未闭合 think 时不该把整段推理留下"


def test_strip_think_removes_code_fence(mod):
    raw = "```markdown\n## 核心信息\n正文\n```"
    out = mod.strip_think(raw)
    assert out.startswith("## 核心信息")
    assert not out.endswith("```")


# ---------- transcript_seg / transcript_complete ----------

def test_transcript_seg_extracts_body(mod):
    note = "## 核心信息\n摘要\n\n## 完整转录（已修正）\n\n第一段。\n\n第二段。"
    seg = mod.transcript_seg(note)
    assert "第一段。" in seg
    assert "第二段。" in seg
    assert "## 核心信息" not in seg


def test_transcript_complete_rejects_truncated_tail(mod):
    """尾部停在半句话 —— 必须判为不完整。

    这里要让长度检查不先触发(给足长度),才能走到尾部截断这一分支。
    """
    body = "这是完整的一句话。" * 20 + "然后又说了半句"
    note = f"## 完整转录（已修正）\n\n{body}"
    ok, why = mod.transcript_complete(note, len(body))
    assert not ok
    assert "截断" in why


def test_transcript_complete_rejects_low_coverage(mod):
    """逐字稿只覆盖转录的 54% —— 笔记总长度够也不行。"""
    body = "这是完整的一句话。" * 20
    note = f"## 完整转录（已修正）\n\n{body}"
    ok, why = mod.transcript_complete(note, 1000)
    assert not ok
    assert "覆盖率" in why


def test_transcript_complete_accepts_healthy_note(mod):
    """健康值:覆盖率 ~1.08 + 句末标点 —— 应通过。"""
    body = "这是完整的一句话。" * 30
    note = f"## 完整转录（已修正）\n\n{body}"
    ok, why = mod.transcript_complete(note, len(body))
    assert ok, why


def test_transcript_complete_accepts_emoji_ending(mod):
    """结尾带表情符号("我们下期见。😊")也算完整 —— 不能误判成截断。"""
    body = "这是完整的一句话。" * 30 + "我是亚力,我们下期见。😊"
    note = f"## 完整转录（已修正）\n\n{body}"
    ok, why = mod.transcript_complete(note, len(body))
    assert ok, why


def test_transcript_seg_accepts_various_heading_styles(mod):
    """LLM 的逐字稿标题写法不固定,都要能定位到。

    实测踩到:「## 完整转录（已修正）」被当成"无逐字稿段",
    白白触发一次 LLM 重试(每次 3 分钟)。
    """
    body = "这是完整的一句话。" * 30
    for heading in [
        '## 完整转录（已修正）',
        '## 完整转录',
        '### 完整转录',
        '# 完整转录',
        '## 二、完整转录（已修正）',
        '## 逐字稿',
        '## 口播原文',
    ]:
        note = f"# 标题\n\n## 其它章节\n\n内容\n\n{heading}\n\n{body}"
        seg = mod.transcript_seg(note)
        assert seg.strip(), f'标题 {heading!r} 没定位到逐字稿段'
        ok, why = mod.transcript_complete(note, len(body))
        assert ok, f'标题 {heading!r} 校验失败: {why}'


def test_transcript_complete_rejects_missing_segment(mod):
    note = "## 核心信息\n只有摘要,没有逐字稿段"
    ok, why = mod.transcript_complete(note, 500)
    assert not ok
    assert "无逐字稿段" in why
