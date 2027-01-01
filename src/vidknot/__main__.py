#!/usr/bin/env python3
"""
VidkNot 统一入口（v0.4.0 通用研究平台框架）

VidkNot — Video Knowledge, Knotted.
视频知识，结成一网。

支持 11+ 自媒体平台（重点: 提取源）:
YouTube, Bilibili, Douyin, Xiaohongshu, Kuaishou, TikTok, Twitter/X,
Instagram, WeChat Channels, Weibo, Vimeo

支持四种笔记平台（保存目标）:
Obsidian, Feishu, Notion, Yuque

支持三种运行模式:
- CLI: python -m vidknot <url> [--destination feishu|yuque|notion|obsidian|both|none]
- MCP: python -m vidknot --mcp
- FastAPI: uvicorn vidknot.api:app

v0.4.0 新增能力:
- 可插拔存储后端 (core/backend)
- 订阅源 schema + 凭证注入保护 (core/source)
- 批处理 driver (core/batch)
- 异步周期调度器 (core/monitor)
"""

import argparse
import os
import sys
from pathlib import Path

from ._version import __version__
from .utils.logger import get_logger

logger = get_logger("vidknot.cli")


def main():
    """智能检测运行模式并启动对应服务"""
    # 加载 .env 文件（不覆盖已有的进程环境变量）
    # 注意：ConfigManager 也会加载 dotenv，这里是为直接读 os.getenv 的调用方
    # （如 transcriber、adapter 等）提供一致的 env 视图
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env", override=False)

    # 统一标准流为 UTF-8：Windows 下默认是本地代码页（中文为 GBK），
    # MCP stdio 协议 / JSON-RPC / CI 日志都要求 UTF-8
    from .utils.stdio import ensure_utf8_stdio
    ensure_utf8_stdio()

    parser = argparse.ArgumentParser(
        description="VidkNot — Video Knowledge, Knotted. 将视频链接转换为结构化笔记，自动保存到飞书文档或 Obsidian Vault。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
运行模式:
  CLI 模式:   python -m vidknot <url> [--destination feishu|yuque|notion|obsidian|both|none]
  MCP 模式:   python -m vidknot --mcp
  API 模式:   uvicorn vidknot.api:app --reload
  素材包模式: python -m vidknot <url> --material      (只采集，不调 LLM/搜索)
  保存模式:   python -m vidknot <url> --save-note note.md  (落库，不调 LLM)

示例:
  # 生成笔记并保存到 Obsidian (默认)
  python -m vidknot https://youtube.com/watch?v=xxx

  # 保存到飞书文档
  python -m vidknot https://bilibili.com/video/BVxxx --destination feishu

  # 仅返回笔记内容，不保存
  python -m vidknot https://youtube.com/watch?v=xxx --destination none

  # 采集素材包（Agent 两段式契约第一段）→ 交给智能体搜证/纠错
  python -m vidknot https://youtube.com/watch?v=xxx --material -o material.json

  # 智能体成稿后回存（Agent 两段式契约第二段）
  python -m vidknot https://youtube.com/watch?v=xxx --save-note note.md

  # 启动 MCP Server (用于 OpenClaw / Claude Desktop)
  python -m vidknot --mcp
        """
    )

    # 运行模式参数
    parser.add_argument("--version", action="version", version=f"vidknot {__version__}",
                        help="显示版本号并退出")
    parser.add_argument("--mcp", action="store_true",
                        help="启动 MCP Stdio 模式 (用于 OpenClaw / Claude Desktop)")
    parser.add_argument("--cli", action="store_true",
                        help="强制使用 CLI 模式 (默认自动检测)")
    parser.add_argument("--check-env", action="store_true",
                        help="检查运行环境依赖是否满足")
    parser.add_argument("--demo", action="store_true",
                        help="Demo 模式: 不调真实 API，用 mock 输出展示完整 pipeline")

    # CLI 参数
    parser.add_argument("url", nargs="?",
                        help="视频 URL (CLI 模式)")
    parser.add_argument("--raw", action="store_true",
                        help="仅输出原始转录文本")
    parser.add_argument("--summary", action="store_true",
                        help="生成结构化笔记 (默认)")
    parser.add_argument("--destination", "-d", default="obsidian",
                        choices=["feishu", "yuque", "notion", "obsidian", "both",
                                 "none",        # 不保存,仅输出 SF 完整文本
                                 "fw",          # 不保存,SF 完整 + FW 时间戳段(issue #8)
                                 "fw_file"],    # 不保存,把 FW 段写到 *.fw.txt(issue #8)
                        help="笔记保存目的地: feishu(飞书)/yuque(语雀)/notion/obsidian(本地)/both(所有)/none(仅返回)/fw(SF+FW双输出)/fw_file(FW段写单独文件)")
    parser.add_argument("--language", "-l", default="auto",
                        help="视频语言: auto/zh/en/ja/ko (默认: auto)")
    parser.add_argument("--output", "-o",
                        help="输出文件路径 (当 destination=none 时)")
    parser.add_argument("--no-cache", action="store_true",
                        help="禁用缓存")
    parser.add_argument("--temp-subdir", default=None,
                        help="自定义临时子目录名(issue #10修复)。默认自动生成 <platform>-<video_id>-<YYYYMMDD-HHMMSS>-<uuid6>/")
    parser.add_argument("--feishu-folder",
                        help="飞书文档保存的文件夹名称")
    parser.add_argument("--obsidian-tags", nargs="+", default=[],
                        help="Obsidian 笔记标签")
    parser.add_argument("--notify", action="store_true", default=True,
                        help="处理完成后发送通知 (通过 OpenClaw 消息回复)")

    # ===== Agent 两段式契约 =====
    parser.add_argument("--material", action="store_true",
                        help=("素材包模式: 只做确定性采集(下载/转写/双ASR差异/待搜证词)，"
                              "输出 JSON 到 stdout 或 -o 文件。不调 LLM、不联网搜索"))
    parser.add_argument("--save-note",
                        help=("保存模式: 把已写好的 Markdown 落库(不调 LLM)。"
                              "值为文件路径，'-' 表示从 stdin 读取"))
    parser.add_argument("--note-title",
                        help="保存模式的笔记标题 (默认取文件名)")
    parser.add_argument("--note-author",
                        help="保存模式的作者")
    parser.add_argument("--note-platform",
                        help="保存模式的来源平台 (如 bilibili)")
    parser.add_argument("--max-candidates", type=int, default=12,
                        help="素材包模式的待搜证词上限 (默认 12)")
    parser.add_argument("--no-diff", action="store_true",
                        help="素材包模式: 跳过 faster-whisper 对照, 不产出差异清单")

    # Dual-ASR 校正参数
    parser.add_argument("--correct", action="store_true", default=None,
                        help="启用双 ASR 校正（默认从 config.yaml 读 enable_correction）")
    parser.add_argument("--no-correct", action="store_true",
                        help="禁用双 ASR 校正")
    parser.add_argument("--correction-version", choices=["v3", "v4"], default=None,
                        help="校正版本: v4 保守（默认）, v3 激进")

    # 批量处理参数
    parser.add_argument("--batch",
                        help="批量处理: URL 列表文件（每行一个 URL，# 开头为注释）")
    parser.add_argument("--batch-dir",
                        help="批量处理: 本地视频/音频文件目录")
    parser.add_argument("--max-workers", type=int, default=3,
                        help="批量处理并发数（默认 3）")

    args = parser.parse_args()

    # 模式检测优先级: check-env > MCP > CLI (有url) > Help
    if args.check_env:
        from .utils.env_check import check_all_requirements, get_install_guide
        all_ok, messages = check_all_requirements()
        for msg in messages:
            print(msg)
        if not all_ok:
            print("\n" + get_install_guide())
            sys.exit(1)
        print("\n[OK] 所有环境检查通过")
        sys.exit(0)

    if args.mcp:
        # MCP Stdio 模式
        from .adapters.mcp_server import run_mcp_server
        run_mcp_server()

    elif args.demo:
        # Demo 模式: 不调任何 API，用 mock 输出展示完整 pipeline
        run_demo(args)

    elif args.material:
        # 素材包模式（Agent 两段式契约 · 第一段）：确定性采集，不调 LLM/搜索
        run_with_error_handling(run_material_cli, args)

    elif args.save_note:
        # 保存模式（Agent 两段式契约 · 第二段）：落库，不调 LLM
        run_with_error_handling(run_save_note_cli, args)

    elif args.batch or args.batch_dir:
        # 批量处理模式
        run_batch_cli(args)

    elif args.url or args.cli:
        # CLI 模式
        if not args.url and args.cli:
            parser.error("CLI 模式需要提供 URL 参数")
        run_cli(args)

    else:
        # 检查是否通过 uvicorn 调用 (FastAPI 模式)
        if "uvicorn" in sys.argv[0] or any("uvicorn" in arg for arg in sys.argv):
            print("启动 FastAPI 模式，请访问 http://localhost:8000/docs")
            return

        parser.print_help()
        sys.exit(1)


def run_with_error_handling(func, args):
    """顶层捕获 VidkNotError，输出带修正建议的友好错误"""
    from .utils.exceptions import VidkNotError

    try:
        func(args)
    except VidkNotError as e:
        logger.error(f"处理失败: {e.message}")
        print(f"\n❌ 错误: {e.message}", file=sys.stderr)
        if e.details:
            print(f"🔍 详情: {e.details}", file=sys.stderr)
        if e.hint:
            print(f"💡 建议: {e.hint}", file=sys.stderr)
        sys.exit(1)


def run_cli(args):
    """CLI 模式入口：顶层捕获 VidkNotError，输出带修正建议的友好错误"""
    run_with_error_handling(_run_cli_impl, args)


def run_material_cli(args):
    """素材包模式（Agent 两段式契约 · 第一段）。

    只做确定性采集：下载 → 字幕/ASR 转写 → 双 ASR 差异 → 待搜证词。
    **不调用任何大模型、不发起任何联网搜索** —— 搜证与校正交给宿主智能体
    用它自己的搜索工具与模型完成。

    输出 JSON（schema: vidknot.material/1）到 stdout 或 -o 指定的文件。
    """
    import json

    from .pipeline.video_knowledge_pipeline import VideoKnowledgePipeline
    from .utils.env_check import check_all_requirements

    if not args.url:
        print("❌ --material 模式需要提供视频 URL", file=sys.stderr)
        sys.exit(2)

    # 采集需要下载与音频提取，依赖 yt-dlp / FFmpeg
    all_ok, messages = check_all_requirements()
    if not all_ok:
        for msg in messages:
            if "❌" in msg:
                logger.error(msg)
        logger.error("请安装缺失的依赖后重试")
        sys.exit(1)

    logger.info(f"采集素材包: {args.url}")
    pipeline = VideoKnowledgePipeline(
        destination="none",
        format="raw",
        language=args.language,
    )
    bundle = pipeline.collect_material(
        args.url,
        with_diff=not args.no_diff,
        max_candidates=args.max_candidates,
    )
    payload = json.dumps(bundle, ensure_ascii=False, indent=2)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload, encoding="utf-8")
        logger.info(f"素材包已保存: {out_path}")
    else:
        print(payload)


def run_save_note_cli(args):
    """保存模式（Agent 两段式契约 · 第二段）。

    把宿主智能体用自己的模型写好的 Markdown 回存到目的地。
    本模式**不调用任何大模型**，也不重新下载/转写视频。
    """
    from .pipeline.video_knowledge_pipeline import VideoKnowledgePipeline

    source = args.save_note
    if source == "-":
        markdown = sys.stdin.read()
        default_title = "视频笔记"
    else:
        note_path = Path(source)
        if not note_path.exists():
            print(f"❌ 笔记文件不存在: {note_path}", file=sys.stderr)
            sys.exit(2)
        markdown = note_path.read_text(encoding="utf-8")
        default_title = note_path.stem

    if not (markdown or "").strip():
        print("❌ 笔记内容为空，未执行保存", file=sys.stderr)
        sys.exit(2)

    title = args.note_title or default_title
    logger.info(f"保存笔记: {title} → {args.destination}")

    pipeline = VideoKnowledgePipeline(
        destination=args.destination,
        format="structured",
        language=args.language,
    )
    saved = pipeline.save_markdown(
        args.url or "",
        markdown,
        metadata={
            "title": title,
            "author": args.note_author or "",
            "duration": 0,
            "source_url": args.url or "",
            "source_platform": args.note_platform or "",
        },
        options={
            "tags": args.obsidian_tags,
            "feishu_folder": args.feishu_folder,
        },
    )

    print("\n" + "=" * 60)
    print(f"✅ 已保存: {saved}")
    print("=" * 60)


def _run_cli_impl(args):
    """CLI 模式主逻辑（同步）"""
    from .pipeline.video_knowledge_pipeline import VideoKnowledgePipeline
    from .utils.cache_manager import CacheManager
    from .utils.env_check import check_all_requirements, check_ffmpeg

    logger.info("VidkNot v%s — Video Knowledge, Knotted.", __version__)

    # 环境检查
    logger.info("检查运行环境...")
    all_ok, messages = check_all_requirements()
    if not all_ok:
        for msg in messages:
            if "❌" in msg:
                logger.error(msg)
        logger.error("请安装缺失的依赖后重试")
        sys.exit(1)

    ffmpeg_ok, ffmpeg_path = check_ffmpeg()
    logger.info(f"FFmpeg: {ffmpeg_path}")

    # 确定模式
    mode = "raw" if args.raw else "summary"
    destination = args.destination

    url = args.url
    logger.info(f"正在处理: {url}")
    logger.info(f"处理模式: {'结构化笔记' if mode == 'summary' else '原始转录'}")
    logger.info(f"目的地: {destination}")

    # 检查缓存
    cache = CacheManager.from_config()
    if not args.no_cache:
        cached = cache.get(url, mode)
        need_fw = destination in ("fw", "fw_file")
        if cached and not (need_fw and not (cached.get("fw_transcription") or "").strip()):
            logger.info("命中缓存!")
            result = cached
        else:
            if cached and need_fw:
                logger.info("命中缓存但缺少 FW 段，按需补跑并回写缓存...")
            result = process_video(url, mode, args.language, args=args)
            cache.set(url, mode, result)
    else:
        result = process_video(url, mode, args.language, args=args)

    # 根据目的地路由(issue #8 fix: fw/fw_file/none 都是"不保存"语义,跳过 pipeline)
    # 注：保存动作放在笔记输出之后 —— 保存失败不应让已生成的笔记丢失
    save_destinations = {"feishu", "yuque", "notion", "obsidian", "both"}
    save_later = destination in save_destinations

    # 输出结果
    # 选择主输出内容
    if mode == "summary":
        output = result.get("markdown", "")
    else:
        output = result.get("transcription", "")

    fw_segments = result.get("fw_transcription") or ""

    # === destination=fw:在主输出后追加 FW 段(issue #8 修复)===
    if destination == "fw" and fw_segments:
        output = (
            f"{output}\n\n"
            "============================================================\n"
            "[FW FasterWhisper 段(带时间戳)]\n"
            "============================================================\n"
            f"{fw_segments}"
        )

    # === destination=fw_file:必须有 -o,把 FW 段写到 *.fw.txt(issue #8 修复)===
    if destination == "fw_file":
        if not args.output:
            logger.error("destination=fw_file 必须配合 -o 参数使用")
            sys.exit(2)
        if not fw_segments:
            logger.warning("destination=fw_file 但 result 中无 fw_transcription")
        # 写主输出
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output)
        logger.info(f"结果已保存: {args.output}")
        # 写 FW 段到单独文件
        if fw_segments:
            fw_path = Path(args.output).with_suffix(".fw.txt")
            with open(fw_path, "w", encoding="utf-8") as f:
                f.write(fw_segments)
            logger.info(f"FW 时间戳段已保存: {fw_path}")
    elif args.output:
        # 其他 destination + -o:只写主输出
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output)
        logger.info(f"结果已保存: {args.output}")
    else:
        # 没 -o:打印到 stdout(issue #8:fw 模式下 FW 段也打印)
        print("\n" + "=" * 60)
        print(output)
        print("=" * 60)

    # === 保存（放在笔记输出之后）===
    if save_later:
        from .utils.exceptions import StorageError

        # 从环境变量构建飞书配置
        feishu_config = None
        if destination in ("feishu", "both"):
            feishu_config = {}
            folder_token = os.getenv("FEISHU_FOLDER_TOKEN") or os.getenv("FEISHU_FOLDER")
            if folder_token:
                feishu_config["default_folder"] = folder_token

        pipeline = VideoKnowledgePipeline(
            destination=destination,
            format=mode,
            language=args.language,
            feishu_config=feishu_config,
        )
        try:
            saved = pipeline.save(result, {
                "feishu_folder": args.feishu_folder or os.getenv("FEISHU_FOLDER_TOKEN") or os.getenv("FEISHU_FOLDER"),
                "obsidian_tags": args.obsidian_tags,
            })
        except StorageError as e:
            # 笔记已生成并输出，这里只报告保存失败
            logger.error(f"保存失败: {e.message}")
            print(f"\n❌ 保存失败: {e.message}", file=sys.stderr)
            if e.details:
                print(f"🔍 详情: {e.details}", file=sys.stderr)
            if e.hint:
                print(f"💡 建议: {e.hint}", file=sys.stderr)
            sys.exit(1)
        logger.info(f"已保存到: {saved}")
        print(f"\n✅ 已保存到: {saved}")


def run_demo(args):
    """Demo 模式: 不调任何 API，用 mock 输出展示完整 pipeline。

    零配置即可试用 —— 不需要 SILICONFLOW_API_KEY / LLM_API_KEY。
    适合：
    - Agent 首次接触 skill 时的烟雾测试
    - README 演示
    - 教学 / 演示场景

    输出：
    - 6 步 pipeline 进度（按时间顺序）
    - 模拟的真实结构化 Markdown 笔记
    - 不写入任何文件 / 调任何 API
    """
    url = args.url or "https://www.bilibili.com/video/BV1xx411c7mD"
    logger.info("Demo 模式启动 (零 API 调用)")

    print("=" * 70)
    print(f"  VidkNot v{__version__} — Demo 模式")
    print("=" * 70)
    print()
    print(f"  输入 URL: {url}")
    print()
    print("  Pipeline 6 步 (mock，不调真实 API):")
    print()

    # Mock 6-step pipeline
    steps = [
        ("Step 1/6", "Downloading audio from Bilibili (mock)", "294.5 KB"),
        ("Step 2/6", "Extracting audio → mp3 (mock)", "146.3 KB"),
        ("Step 3/6", "Transcribing via SiliconFlow (mock)", "2148 chars"),
        ("Step 4/6", "Cross-validating with faster-whisper (mock)", "5096 chars"),
        ("Step 5/6", "Generating structured notes via LLM (mock)", "1856 chars"),
        ("Step 6/6", f"Format: {args.destination or 'obsidian'}", "skipped (demo)"),
    ]
    for step, action, result in steps:
        print(f"  [{step}] {action} ... ✓ ({result})")

    print()
    print("-" * 70)
    print("  示例输出（这是 mock 笔记，结构是真实的，文本是占位的）")
    print("-" * 70)
    print()

    # Mock Markdown note
    note = f"""---
title: "[Demo] VidkNot 演示笔记 — {url}"
date: 2026-08-10
platform: bilibili
duration: 4:54
author: "[Mock Author]"
tags: [vidknot, demo, mock]
---

# VidkNot Demo 笔记

> **注意**：这是 VidkNot Demo 模式生成的占位笔记，**未调用任何真实 API**。
> 真实运行需要 `SILICONFLOW_API_KEY` + `LLM_API_KEY`（参见 SKILL.md）。

## 主题 (Topic)

[Mock] VidkNot v0.4.1 平台框架能力演示

## 摘要 (Summary)

[Mock] 本视频是 VidkNot 的功能演示，涵盖 11+ 自媒体平台支持、双 ASR 交叉校验、
OpenAI 兼容 LLM 笔记生成、可插拔存储后端、异步周期调度器等 v0.4.x 新能力。

## 关键要点 (Key Points)

1. 支持 11+ 自媒体平台（YouTube, Bilibili, Douyin, Xiaohongshu, Kuaishou,
   TikTok, Twitter/X, Instagram, WeChat, Weibo, Vimeo）
2. 双 ASR 交叉校验：SiliconFlow SenseVoice + 本地 faster-whisper
3. OpenAI 兼容 LLM（GLM-4 / GPT-4o / Qwen / Doubao / DeepSeek 等）
4. 4 个笔记平台目标：Obsidian / Feishu / Notion / Yuque
5. v0.4.0 新增：可插拔 backend、订阅源、批处理、周期调度器
6. 隐私保护：主动拒绝 8 类凭证模式注入

## 术语 (Terms)

| 术语 | 解释 |
| --- | --- |
| ASR | Automatic Speech Recognition，自动语音识别 |
| LLM | Large Language Model，大语言模型 |
| MCP | Model Context Protocol，AI 智能体调用外部工具的协议 |
| Backend | 笔记存储后端（可插拔） |

## 引用 (Quotes)

> "VidkNot — Video Knowledge, Knotted. 视频知识，结成一网。"

## 时间戳 (Timestamps)

- 00:00 - 项目介绍
- 00:42 - 11+ 自媒体平台
- 01:38 - 双 ASR 交叉校验
- 02:54 - LLM 笔记生成
- 04:12 - 存储后端集成

## 元数据 (Metadata)

- VidkNot 版本: v{__version__}
- 输入 URL: {url}
- 处理模式: demo
- 时间: 2026-08-10
"""

    print(note)
    print("-" * 70)
    print()
    print("  Demo 完成！")
    print()
    print("  真实运行:")
    print("    1. 配置 .env:  echo 'SILICONFLOW_API_KEY=sk-xxx' > .env")
    print(f"    2. 运行:      vidknot '{url}'")
    print()
    print("  完整文档: SKILL.md / README.md / docs/CONFIG.md")
    print("=" * 70)


LOCAL_MEDIA_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v",
    ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac",
}


def run_batch_cli(args):
    """批量处理模式: --batch urls.txt 和/或 --batch-dir ./videos/"""
    import json

    from .pipeline.video_knowledge_pipeline import VideoKnowledgePipeline

    mode = "raw" if args.raw else "summary"
    all_results: list[dict] = []

    # ---- URL 批量 ----
    if args.batch:
        batch_file = Path(args.batch)
        if not batch_file.exists():
            logger.error(f"批量文件不存在: {batch_file}")
            sys.exit(1)
        urls = [
            line.strip()
            for line in batch_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        logger.info(f"批量处理 {len(urls)} 个 URL (并发 {args.max_workers})...")

        pipeline = VideoKnowledgePipeline(
            destination=args.destination,
            format=mode,
            language=args.language,
            use_cache=not args.no_cache,
        )
        save_options = None if args.destination == "none" else {
            "feishu_folder": args.feishu_folder,
            "obsidian_tags": args.obsidian_tags,
        }
        all_results.extend(
            pipeline.run_batch(urls, max_workers=args.max_workers, save_options=save_options)
        )

    # ---- 本地目录批量 ----
    if args.batch_dir:
        batch_dir = Path(args.batch_dir)
        if not batch_dir.is_dir():
            logger.error(f"目录不存在: {batch_dir}")
            sys.exit(1)
        files = sorted(
            f for f in batch_dir.iterdir()
            if f.is_file() and f.suffix.lower() in LOCAL_MEDIA_EXTENSIONS
        )
        logger.info(f"批量处理 {len(files)} 个本地媒体文件...")
        for media_file in files:
            logger.info(f"处理本地文件: {media_file.name}")
            try:
                result = process_local_video(media_file, mode, args.language)
                result["success"] = True
                all_results.append(result)
            except Exception as e:
                logger.error(f"本地文件处理失败 {media_file.name}: {e}")
                all_results.append({
                    "url": str(media_file),
                    "success": False,
                    "error": str(e),
                })

    # ---- 汇总输出 ----
    ok = sum(1 for r in all_results if r.get("success"))
    summary = {
        "total": len(all_results),
        "success": ok,
        "failed": len(all_results) - ok,
        "results": [
            {
                "url": r.get("url") or r.get("source_url", ""),
                "success": r.get("success", False),
                "title": r.get("title", ""),
                "error": r.get("error"),
                "saved_to": r.get("saved_to"),
            }
            for r in all_results
        ],
    }
    print("\n" + "=" * 60)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("=" * 60)


def process_local_video(file_path: Path, mode: str, language: str) -> dict:
    """处理本地视频/音频文件（无需下载，直接转录）"""
    from .core.processor import ContentProcessor
    from .core.transcriber import SiliconFlowASR, get_transcriber

    metadata = {
        "title": file_path.stem,
        "uploader": "",
        "duration": 0,
        "url": str(file_path),
        "platform": "local",
    }

    # 视频格式需要先抽音频（SiliconFlow 不接受 mp4/mkv/mov）
    # Hermes agent (上海服务器) 2026-08 实测：mp4 传给 SiliconFlow 被拒，
    # 错误信息误导成“SSL 握手失败”，其实是格式不支持。
    transcribe_path = file_path
    video_extensions = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v"}
    if (
        file_path.suffix.lower() in video_extensions
        and file_path.exists()
    ):
        from .core.downloader import VideoDownloader
        logger.info(f"视频格式 {file_path.suffix} → ffmpeg 转 mp3")
        tmp_dl = VideoDownloader(output_dir=str(file_path.parent / ".vidknot_tmp"))
        transcribe_path = tmp_dl._extract_audio(file_path, file_path.stem)
        logger.info(f"转码完成: {transcribe_path}")

    logger.info(f"正在转录本地文件 (SiliconFlow): {transcribe_path.name}")
    try:
        transcription = SiliconFlowASR().transcribe(transcribe_path, language=language)
    except Exception as e:
        from .utils.config_manager import ConfigManager
        fallback_provider = ConfigManager().get(
            "platforms", "transcription", "fallback_provider", default="openai_whisper"
        )
        logger.warning(f"SiliconFlow 转录失败: {e}，回退到 {fallback_provider}")
        transcription = get_transcriber(fallback_provider).transcribe(
            transcribe_path, language=language
        )

    result = {
        "title": metadata["title"],
        "author": "",
        "duration": 0,
        "source_url": str(file_path),
        "transcription": transcription,
        "metadata": metadata,
        "url": str(file_path),
    }

    if mode == "summary":
        processor = ContentProcessor()
        processed = processor.summarize(transcription, metadata)
        result["markdown"] = processed["markdown"]
        result["structured"] = _build_structured(transcription, metadata)
    else:
        result["markdown"] = transcription

    return result


def generate_images_markdown(metadata: dict, image_paths: list) -> str:
    """为纯图片内容生成 Markdown"""
    from datetime import date

    title = metadata.get("title", "小红书图片笔记")
    url = metadata.get("url", "")
    image_dir = metadata.get("image_paths", [])

    lines = [
        "---",
        f"title: {title}",
        f"source: {url}",
        f"date: {date.today().isoformat()}",
        "platform: xiaohongshu",
        "type: images",
        "---",
        "",
        f"# {title}",
        "",
        f"来源: {url}",
        "",
        f"图片数量: {len(image_paths)} 张",
        "",
        "## 图片列表",
        "",
    ]

    for i, img_path in enumerate(image_paths, 1):
        filename = Path(img_path).name
        lines.append(f"### 图片 {i}")
        lines.append(f"![图片 {i}]({filename})")
        lines.append("")

    lines.append("---")
    lines.append(f"*图片保存目录: {image_dir[0].rsplit('/', 1)[0] if image_dir else '未知'}*")

    return "\n".join(lines)


def process_video(url: str, mode: str, language: str, args=None) -> dict:
    """处理视频的完整流程（同步）"""
    from .core.corrector import DualASRCorrector
    from .core.downloader import VideoDownloader
    from .core.processor import ContentProcessor
    from .core.transcriber import FasterWhisperASR, SiliconFlowASR, get_transcriber

    strategy = _get_transcription_strategy()

    logger.info("正在下载...")
    # 默认子目录命名(issue #10):<video_id>-<YYYYMMDD-HHMMSS>-<uuid 前 6 位>
    # 加 uuid 后缀防止并发批处理同秒竞争(审核要求)
    if args is not None and getattr(args, "temp_subdir", None):
        subdir = args.temp_subdir
    else:
        import uuid
        from datetime import datetime
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        unique_suffix = uuid.uuid4().hex[:6]
        # 用平台名 + unknown id + 时间戳 + uuid
        # (下载后获取 video_id 会重命名)
        subdir = f"unknown-{timestamp}-{unique_suffix}"
    downloader = VideoDownloader(subdir=subdir)
    # 非字幕优先策略时直接强制下载音频，避免先拿字幕再重下
    file_path, metadata = downloader.download_audio_with_metadata(
        url, force_audio=(strategy != "subtitle_first")
    )
    # 下载后,若获取到视频 ID,重命名 unknown-* 子目录为 <platform>-<id>-<timestamp>-<uuid6>
    video_id = metadata.get("id") or metadata.get("aweme_id") or metadata.get("bvid")
    platform = metadata.get("platform", "")
    if video_id and downloader.subdir and downloader.subdir.startswith("unknown-"):
        old_dir = downloader.output_dir
        # 保留 -<ts>-<uuid6> 后缀(避免并发冲突)
        # original format: "unknown-<YYYYMMDD>-<HHMMSS>-<uuid6>"
        # suffix: "-<YYYYMMDD>-<HHMMSS>-<uuid6>"
        if downloader.subdir.startswith("unknown-"):
            suffix = "-" + downloader.subdir[len("unknown-"):]
        else:
            suffix = "-" + downloader.subdir
        platform_prefix = platform if platform else "video"
        new_subdir = f"{platform_prefix}-{video_id}{suffix}"
        new_dir = old_dir.parent / new_subdir
        try:
            if old_dir.exists() and not new_dir.exists():
                old_dir.rename(new_dir)
                downloader.output_dir = new_dir
                downloader.subdir = new_subdir
                # 更新 file_path:rename 后旧路径失效,需重新指向新位置
                if file_path:
                    file_path = new_dir / file_path.relative_to(old_dir)
                logger.info(
                    f"[元信息] 子目录已重命名: {old_dir.name} → {new_dir.name}"
                )
        except Exception as e:
            logger.warning(f"子目录重命名失败: {e}")
    logger.info(f"下载完成: {metadata.get('title', 'Unknown')}")

    result = {
        "title": metadata.get("title"),
        "author": metadata.get("uploader"),
        "duration": metadata.get("duration"),
        "source_url": url,
        "transcription": "",
        "metadata": metadata,
    }

    if metadata.get("is_images_only"):
        image_count = metadata.get("image_count", 0)
        image_paths = metadata.get("image_paths", [])
        result["transcription"] = ""
        result["markdown"] = generate_images_markdown(metadata, image_paths)
        result["is_images_only"] = True
        logger.info(f"纯图片笔记: {image_count} 张图片")
        return result

    # ---- 字幕优先：平台已提供官方字幕时跳过 ASR ----
    subtitle_text = metadata.get("subtitle_text")
    if subtitle_text:
        logger.info(
            f"使用平台字幕 ({metadata.get('transcription_source', 'subtitle')})，"
            f"跳过 ASR ({len(subtitle_text)} 字符)"
        )
        result["transcription"] = subtitle_text
        result["transcription_source"] = metadata.get("transcription_source", "subtitle")

        if mode == "summary":
            logger.info("正在生成结构化笔记...")
            processor = ContentProcessor()
            processed = processor.summarize(result["transcription"], metadata)
            result["markdown"] = processed["markdown"]
            result["structured"] = _build_structured(result["transcription"], metadata)
            logger.info("笔记生成完成")
        else:
            result["markdown"] = result["transcription"]
        return result

    # ---- ASR 转录路径 ----
    if file_path is None:
        # 字幕路径未拿到音频（理论上不应发生），强制重新下载
        logger.info("未获取到音频，强制重新下载...")
        file_path, metadata = downloader.download_audio_with_metadata(url, force_audio=True)
        result["metadata"] = metadata

    # 是否启用双 ASR 校正
    enable_correction = _should_correct(args)
    correction_version = _get_correction_version(args)
    corrected_text = None
    correction_meta = None

    # Step 1: 云端 SiliconFlow 转录（主转录源，失败时用兜底 provider）
    logger.info("正在转录 (SiliconFlow)...")
    sf_transcriber = SiliconFlowASR()
    try:
        sf_transcription = sf_transcriber.transcribe(file_path, language=language)
    except Exception as e:
        fallback_provider = _get_fallback_provider()
        logger.warning(f"SiliconFlow 转录失败: {e}，回退到 {fallback_provider}")
        fallback = get_transcriber(fallback_provider)
        sf_transcription = fallback.transcribe(file_path, language=language)
        result["transcription_source"] = fallback_provider
    logger.info(f"主转录完成: {len(sf_transcription)} 字符")

    if enable_correction:
        # Step 2: 本地 faster-whisper 转录（用作对照）
        logger.info("正在转录 (FasterWhisper, 用于交叉验证)...")
        try:
            fw_transcriber = FasterWhisperASR()
            fw_transcription = fw_transcriber.transcribe(file_path, language=language or "zh")
            logger.info(f"FasterWhisper 转录完成: {len(fw_transcription)} 字符")

            # Step 3: 双 ASR 校正
            logger.info(f"开始双 ASR 校正 ({correction_version})...")
            corrector = DualASRCorrector(version=correction_version)
            correction_result = corrector.correct(
                fw_text=fw_transcription,
                sf_text=sf_transcription,
                video_title=metadata.get("title", ""),
            )
            corrected_text = correction_result["corrected_text"]
            correction_meta = {
                "version": correction_version,
                "diff_count": correction_result["diff_count"],
                "n_segments": correction_result["n_segments"],
                "decision_table": correction_result["decision_table"],
                "search_evidence": correction_result["search_evidence"],
            }
            logger.info(
                f"校正完成: {correction_result['n_segments']} 段, "
                f"{correction_result['diff_count']} 处差异"
            )
            # 保留 FW 原始时间戳段(供 destination=fw/fw_file 使用,issue #8)
            result["fw_transcription"] = fw_transcription
        except Exception as e:
            logger.warning(f"双 ASR 校正失败，回退到 SiliconFlow 单源: {e}")
            corrected_text = None
            correction_meta = {"error": str(e)}
            # 校正失败但 FW 段已经在 except 前算出(776 行),
            # 验证变量是否在 except 作用域内可用;
            # 若不可用,补跑一次 FW(避免白烧 CPU)
            if "fw_transcription" in locals() and fw_transcription:
                result["fw_transcription"] = fw_transcription
                logger.info(f"校正失败但 FW 段已保留: {len(fw_transcription)} 字符")
            else:
                logger.warning("校正失败且 FW 段不可用,跳过保留")

    # 选择最终转录文本
    if corrected_text:
        # 校正版优先（保留时间戳结构）
        result["transcription"] = corrected_text
        result["transcription_siliconflow"] = sf_transcription
        result["correction"] = correction_meta
    else:
        result["transcription"] = sf_transcription

    # === issue #8:为 destination=fw / fw_file 补跑 FW 段 ===
    # 仅在需要 FW 段时才跑,避免对 obsidian 用户造成性能回归
    if "fw_transcription" not in result:
        # 检查 destination(从 args 拿)— 只有 fw/fw_file 才需要
        need_fw = False
        if args is not None:
            dest = getattr(args, "destination", None)
            if dest in ("fw", "fw_file"):
                need_fw = True
        if need_fw:
            try:
                fw_only = FasterWhisperASR().transcribe(
                    file_path, language=language or "zh"
                )
                result["fw_transcription"] = fw_only
                logger.info(f"补充 FW 段: {len(fw_only)} 字符")
            except Exception as e:
                logger.warning(f"FW 补充失败: {e}")
        # else:不需要 FW 段(默认 obsidian/feishu 等),跳过(避免性能回归)

    if mode == "summary":
        logger.info("正在生成结构化笔记...")
        from .core.processor import ContentProcessor, resolve_markdown

        processor = ContentProcessor()
        processed = processor.summarize(result["transcription"], metadata)
        markdown = resolve_markdown(processed.get("markdown"), result["transcription"])
        if not (processed.get("markdown") or "").strip():
            # LLM 只返回了推理内容（响应被 max_tokens 截断），回退到原始转录，
            # 而不是把推理噪音当成笔记落库
            logger.warning("LLM 未返回有效笔记内容，回退到原始转录文本")
        result["markdown"] = markdown
        # 把校正信息附加到元数据，供 feishu_writer 等适配器使用
        if correction_meta:
            processed.setdefault("metadata", {}).setdefault("correction", correction_meta)
            result["markdown"] = processed["markdown"]
        result["structured"] = _build_structured(
            result["transcription"], metadata, correction_meta
        )
        logger.info("笔记生成完成")
    else:
        result["markdown"] = result["transcription"]

    return result


def _build_structured(transcription: str, metadata: dict, correction_meta: dict | None = None) -> dict:
    """生成结构化 JSON（LLM 失败时回退最小结构）"""
    from .core.processor import ContentProcessor

    try:
        processor = ContentProcessor()
        structured = processor.extract_structured(transcription, metadata)
    except Exception as e:
        logger.warning(f"结构化 JSON 提取失败，使用最小结构: {e}")
        structured = {
            "topics": [],
            "entities": [],
            "key_points": [],
            "summary_one_line": "",
            "tags": [],
        }

    # 带时间戳的字幕分段（平台提供时，如 youtube_transcript_api）
    structured["segments"] = metadata.get("subtitle_segments", [])

    # 校正置信度（双 ASR 校正时）
    if correction_meta and "diff_count" in correction_meta:
        n_segments = max(correction_meta.get("n_segments", 1) or 1, 1)
        diff_count = correction_meta.get("diff_count", 0) or 0
        structured["correction_confidence"] = round(max(0.0, 1.0 - diff_count / n_segments / 5), 2)

    return structured


def _should_correct(args) -> bool:
    """决定是否启用双 ASR 校正"""
    from .utils.config_manager import ConfigManager
    config = ConfigManager()
    cfg_default = config.get("settings", "enable_correction", default=True)

    if args is None:
        return cfg_default
    if args.no_correct:
        return False
    if args.correct:
        return True
    return cfg_default


def _get_transcription_strategy() -> str:
    """获取转录策略: subtitle_first | siliconflow_only | faster_whisper_only | dual_asr"""
    from .utils.config_manager import ConfigManager
    config = ConfigManager()
    return config.get("platforms", "transcription", "strategy", default="subtitle_first")


def _get_fallback_provider() -> str:
    """获取兜底转录 provider"""
    from .utils.config_manager import ConfigManager
    config = ConfigManager()
    return config.get(
        "platforms", "transcription", "fallback_provider", default="openai_whisper"
    )


def _get_correction_version(args) -> str:
    """获取校正版本"""
    from .utils.config_manager import ConfigManager
    config = ConfigManager()
    cfg_version = config.get("settings", "correction_version", default="v4")

    if args is None:
        return cfg_version
    if args.correction_version:
        return args.correction_version
    return cfg_version


if __name__ == "__main__":
    main()
