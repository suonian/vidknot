#!/usr/bin/env python3
"""抖音账号全量视频 → 飞书 docx 笔记(含视频 + 封面)

流程:
  TikHub 直链 → 下载视频 mp4 + 下载封面 jpg
  → ffmpeg 抽音频 → 分段 SiliconFlow 转录 → MiniMax-M3 生成笔记
  → lark drive +import (docx)
  → lark docs +media-insert (封面图 + 视频文件)

环境变量:
  BATCH_WORK     工作目录
  BATCH_FOLDER   飞书目标文件夹 token
  BATCH_VIDEOS   视频 JSON 路径
  BATCH_MEDIA    是否保留本地视频 (默认 1)
"""
import os
import re
import sys
import json
import time
import shutil
import subprocess
import requests
import openai

WORK = os.environ.get('BATCH_WORK', '/tmp/vidknot/batch')
VIDEOS_JSON = os.environ.get('BATCH_VIDEOS', '')
FOLDER_TOKEN = os.environ.get('BATCH_FOLDER', '')
KEEP_MEDIA = os.environ.get('BATCH_MEDIA', '1') == '1'
CHUNK_SEC = 700

NOTES = f'{WORK}/notes'
MEDIA = f'{WORK}/media'
for d in (NOTES, MEDIA):
    os.makedirs(d, exist_ok=True)

with open('/home/suonian/.hermes/.env') as f:
    ENV = f.read()
TIKHUB_KEY = re.search(r'TIKHUB_API_KEY=(\S+)', ENV).group(1)
SF_KEY = re.search(r'SILICONFLOW_API_KEY=(\S+)', ENV).group(1)
MINIMAX_KEY = re.search(r'MINIMAX_API_KEY=(\S+)', ENV).group(1)

UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
      'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36')
HEADERS = {'Referer': 'https://www.douyin.com/', 'User-Agent': UA}


def log(msg):
    print(f'[{time.strftime("%H:%M:%S")}] {msg}', flush=True)


def download(url, out_path, referer=True, threads=8, tag=''):
    """并行分片下载。抖音 CDN 单连接经常只有 ~3KB/s,IP 总带宽封顶 ~1MB/s,
    支持 Range(206),所以用多线程分片。
    分片直接落盘(不攒内存),避免 RSS 爆掉。
    tag 参与分片目录命名,避免不同码率的残留分片被误复用。"""
    h = dict(HEADERS) if referer else {'User-Agent': UA}
    # 先探测总大小
    total = 0
    try:
        r = requests.head(url, headers=h, timeout=30, allow_redirects=True)
        total = int(r.headers.get('Content-Length') or 0)
    except Exception:
        pass

    if total <= 0 or threads <= 1:
        with requests.get(url, headers=h, stream=True, timeout=1800) as r:
            r.raise_for_status()
            with open(out_path, 'wb') as f:
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    f.write(chunk)
        return os.path.getsize(out_path)

    from concurrent.futures import ThreadPoolExecutor
    part_dir = f'{out_path}.parts{("_" + tag) if tag else ""}'
    os.makedirs(part_dir, exist_ok=True)
    part_size = (total + threads - 1) // threads

    def fetch(i):
        start = i * part_size
        end = min(start + part_size - 1, total - 1)
        if start > end:
            return i, 0
        pfile = f'{part_dir}/p{i:03d}'
        want = end - start + 1
        for attempt in range(4):
            try:
                if os.path.exists(pfile) and os.path.getsize(pfile) == want:
                    return i, want
                hh = dict(h)
                hh['Range'] = f'bytes={start}-{end}'
                got = 0
                with requests.get(url, headers=hh, stream=True, timeout=1800) as r:
                    r.raise_for_status()
                    with open(pfile, 'wb') as pf:
                        for chunk in r.iter_content(chunk_size=1024 * 256):
                            pf.write(chunk)
                            got += len(chunk)
                if got == want:
                    return i, got
            except Exception:
                time.sleep(3)
        raise RuntimeError(f'分片 {i} 下载失败')

    with ThreadPoolExecutor(max_workers=threads) as ex:
        list(ex.map(fetch, range(threads)))

    with open(out_path, 'wb') as f:
        for i in range(threads):
            pfile = f'{part_dir}/p{i:03d}'
            if os.path.exists(pfile):
                with open(pfile, 'rb') as pf:
                    while True:
                        buf = pf.read(1024 * 1024)
                        if not buf:
                            break
                        f.write(buf)
    shutil.rmtree(part_dir, ignore_errors=True)
    return os.path.getsize(out_path)


def compress_video(src, dst, height=720, maxrate='2500k'):
    """压到 720p H.264 + 限码率。4K 原片 500MB+ 在飞书里没法在线播,
    720p + 2.5Mbps 码率约 30-40MB,内嵌播放器流畅,且观感无损。"""
    if os.path.exists(src) and os.path.getsize(src) < 45 * 1024 * 1024:
        return src  # 已经够小,直接用
    cmd = ['ffmpeg', '-y', '-i', src, '-vf', f'scale=-2:{height}',
           '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '30',
           '-maxrate', maxrate, '-bufsize', '5000k',
           '-c:a', 'aac', '-b:a', '96k', '-movflags', '+faststart', dst]
    r = subprocess.run(cmd, capture_output=True, timeout=3600)
    if os.path.exists(dst) and os.path.getsize(dst) > 10000:
        return dst
    return src  # 压缩失败就用原片


def pick_video_url(vid):
    """优先选 720p 码率。抖音默认 play_addr 多数已是 720p,
    但个别是 4K(500MB+),CDN 按 IP 限速 ~1MB/s,选低码率能省大量时间。
    返回 (url, gear_name)"""
    br = vid.get('bit_rate', [])
    prefs = ['normal_720_0', 'low_720_0', '720_1_1', '720_2_1', '720_3_1', '720_4_1',
             'normal_540_0', 'low_540_0', 'lower_540_0']
    for p in prefs:
        for b in br:
            if b.get('gear_name') == p:
                u = b.get('play_addr', {}).get('url_list', [None])[0]
                if u:
                    return u, p
    urls = vid.get('play_addr', {}).get('url_list', [])
    return (urls[0] if urls else None), 'default'


def get_direct_url(aweme_id):
    import tikhub
    client = tikhub.TikHub(api_key=TIKHUB_KEY)
    r = client.douyin_web.fetch_one_video_by_share_url(
        share_url=f'https://www.douyin.com/video/{aweme_id}')
    aweme = r.get('data', {}).get('aweme_detail', {})
    urls = aweme.get('video', {}).get('play_addr', {}).get('url_list', [])
    return urls[0] if urls else None


def extract_audio(mp4_path, mp3_path):
    subprocess.run(['ffmpeg', '-y', '-i', mp4_path, '-vn', '-ac', '1', '-ar', '16000',
                    '-b:a', '64k', mp3_path], capture_output=True, timeout=1800)
    return os.path.exists(mp3_path)


def get_duration(path):
    r = subprocess.run(['ffprobe', '-i', path, '-show_entries', 'format=duration',
                        '-v', 'quiet', '-of', 'csv=p=0'], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def split_audio(mp3_path, prefix):
    dur = get_duration(mp3_path)
    n = max(1, int(dur // CHUNK_SEC) + 1)
    parts = []
    for i in range(n):
        out = f'{prefix}_p{i+1}.mp3'
        subprocess.run(['ffmpeg', '-y', '-i', mp3_path, '-ss', str(i * CHUNK_SEC),
                        '-t', str(CHUNK_SEC), '-c', 'copy', out],
                       capture_output=True, timeout=600)
        if os.path.exists(out) and os.path.getsize(out) > 1000:
            parts.append(out)
    return parts


def sf_transcribe(audio_path):
    with open(audio_path, 'rb') as f:
        files = {'file': (os.path.basename(audio_path), f, 'audio/mpeg')}
        data = {'model': 'FunAudioLLM/SenseVoiceSmall', 'language': 'zh'}
        headers = {'Authorization': f'Bearer {SF_KEY}'}
        r = requests.post('https://api.siliconflow.cn/v1/audio/transcriptions',
                          files=files, data=data, headers=headers, timeout=1800)
    r.raise_for_status()
    return r.json().get('text', '')


def llm(prompt, max_tokens=32000, timeout=420, tries=3):
    """MiniMax-M3 直连。服务端偶发挂死(连接 ESTAB 但零字节流入),
    所以用较短超时 + 重试,单次失败快速换一次。"""
    client = openai.OpenAI(api_key=MINIMAX_KEY,
                            base_url='https://api.minimaxi.com/v1', timeout=timeout)
    last = None
    for i in range(tries):
        try:
            t0 = time.time()
            resp = client.chat.completions.create(
                model='MiniMax-M3',
                messages=[{'role': 'user', 'content': prompt}],
                max_tokens=max_tokens, temperature=0.3)
            content = resp.choices[0].message.content or ''
            log(f'  🤖 LLM {time.time()-t0:.0f}s / {len(content)} 字符')
            return content
        except Exception as e:
            last = e
            log(f'  ⚠️ LLM 失败 {i+1}/{tries}: {str(e)[:110]}')
            time.sleep(5)
    raise last


def transcript_seg(note):
    """从笔记里取出「完整转录」段的正文。

    标题写法不固定,实测见过这几种:
      ## 完整转录（已修正）   ← LLM 实际输出,带括号后缀
      ## 完整转录
      ### 完整转录            ← 三级标题
      ## 二、完整转录（已修正）  ← 带中文序号
      # 逐字稿
    所以标题正则要宽松:任意层级 + 可选前缀 + 关键词 + 任意后缀。
    """
    ms = list(re.finditer(r'^#{1,4}\s*[^\n]{0,12}?(?:完整转录|逐字稿|口播原文)[^\n]*$',
                          note, re.M))
    if not ms:
        return ''
    rest = note[ms[-1].end():]
    # 逐字稿段到下一个标题为止
    nxt = re.search(r'^#{1,4}\s+\S', rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def transcript_complete(note, transcript_len):
    """校验逐字稿段是否完整覆盖原转录。

    健康值:逐字稿段长度 ≈ 转录长度 × 1.02~1.15(补了标点和断句),
    且结尾是句末标点。低于 85% 或结尾不完整 = 被 LLM 截断了。
    """
    seg = transcript_seg(note)
    if not seg:
        return False, '无逐字稿段'
    if transcript_len and len(seg) < transcript_len * 0.85:
        return False, f'逐字稿仅 {len(seg)} 字符,转录 {transcript_len} 字符(覆盖率 {len(seg)/transcript_len:.0%})'
    # 结尾判定:逐字稿必须以句末标点结束。但结尾常带表情符号
    # (如"我们下期见。😊"),要先剥掉尾部的空白和表情再看。
    tail = seg.rstrip()
    tail = re.sub(r'[\s\U0001F300-\U0001FAFF\U00002600-\U000027BF️]+$', '', tail)
    if not re.search(r'[。！？」）\.]$', tail):
        return False, f'逐字稿尾部截断: …{tail[-40:]}'
    return True, ''


def strip_think(text):
    """剥掉 MiniMax-M3 的 <think> 推理块。

    坑:推理内容走同一个 content 字段,当输出被 max_tokens 截断时
    <think> 没有闭合标签,`<think>.*?</think>` 正则匹配不到任何东西,
    结果整段推理被当成笔记正文,真正的笔记(在推理之后)全部丢失。
    所以这里要同时处理"闭合"和"未闭合"两种情况,并在未闭合时
    优先去找正文起点(第一个 Markdown 一级/二级标题)。
    """
    t = text
    # 1) 闭合的 think 块:整块删除
    t = re.sub(r'<think>.*?</think>', '', t, flags=re.DOTALL)
    # 2) 未闭合的 think 块:取 <think> 之后、第一个 markdown 标题之前的内容
    if '<think>' in t:
        head, sep, tail = t.partition('<think>')
        m = re.search(r'^#{1,2}\s+\S', tail, flags=re.MULTILINE)
        t = tail[m.start():] if m else tail
    # 3) 代码围栏
    t = re.sub(r'^```[a-zA-Z]*\n?', '', t, flags=re.MULTILINE)
    t = re.sub(r'\n```\s*$', '', t)
    return t.strip()


def note_body_len(note):
    """笔记正文字符数(不含标题行),用于校验 LLM 是否真的产出了正文。"""
    return len(note.strip())


def lark_import(md_path, name):
    r = subprocess.run(['/usr/local/bin/lark', 'drive', '+import',
                        '--type', 'docx', '--file', md_path,
                        '--folder-token', FOLDER_TOKEN, '--name', name, '--as', 'bot'],
                       capture_output=True, text=True, timeout=300)
    try:
        data = json.loads(r.stdout)
        if data.get('ok'):
            return data['data']['token']
    except Exception:
        pass
    return None


def media_insert(doc_token, file_path, mtype, caption, width=None):
    """lark docs +media-insert 有路径白名单,只接受 cwd 内的相对路径
    (绝对路径会被判定为 outside allowlist)。这里统一转相对路径并把 cwd
    设在媒体目录。"""
    cmd = ['/usr/local/bin/lark', 'docs', '+media-insert',
           '--doc', doc_token, '--type', mtype,
           '--file', os.path.basename(file_path), '--as', 'bot']
    if caption:
        cmd += ['--caption', caption]
    if mtype == 'file':
        cmd += ['--file-view', 'preview']
    if width:
        cmd += ['--width', str(width)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600,
                       cwd=os.path.dirname(os.path.abspath(file_path)))
    try:
        data = json.loads(r.stdout)
        if data.get('ok'):
            return True
        log(f'    media-insert 失败: {data.get("error",{}).get("message","")[:150]}')
        return False
    except Exception:
        log(f'    media-insert 异常: {(r.stdout + r.stderr)[:150]}')
        return False


NOTE_PROMPT = """你是专业视频笔记助手。下面是一段短视频的完整口播转录文本。

## 任务
生成结构化 Markdown 笔记，要求：

1. **开篇"核心信息"**：用 3-5 句话说清这条视频讲什么、给谁看、核心结论
2. **"关键要点"**：5-8 条要点，每条一句话说清一个核心观点
3. **"详细内容"**：按语义拆成 3-6 个小节（用 ### 标题），还原视频的论证结构和案例
4. **"重要引用/金句"**：摘出 3-6 条有信息量的原话（必须逐字来自转录，不要改写）
5. **"专业术语/概念解释"**：解释视频里出现的 3-6 个技术/业务概念
6. **"完整转录（已修正）"**：把转录全文按语义分段整理，去掉 🎼 标记，修正明显的听写错误（如同音字、英文缩写丢失字母），不润色、不改原意、不增加任何原视频没有的内容。**这一段必须完整覆盖输入转录的全部内容，一句都不能漏，结尾必须落在原视频的最后一句上。**

## 严格约束
- 只使用转录文本里出现的信息，禁止补充外部知识、禁止编造案例、禁止加入你没听到的内容
- 不确定的地方不要猜，宁可略过
- 金句必须逐字来自转录
- 英文术语、英文引语保留原文，不要翻译成中文
- 讲软件/工具/模型的视频，把具体版本号、参数名、价格数字准确保留
- **「完整转录」段的长度必须 ≥ 输入转录的长度**。逐字稿被截断比不写更严重，宁可其他章节短一点也要保证逐字稿完整。

## 转录文本
{transcript}
"""


def process(video, idx, total):
    aweme_id = video['aweme_id']
    desc = video.get('desc', '').split('\n')[0].strip()
    stat = video.get('statistics', {})
    dur = video.get('video', {}).get('duration', 0) / 1000
    author = video.get('author', {}).get('nickname', '')
    vid = video.get('video', {})

    log(f'=== [{idx}/{total}] {aweme_id} | {dur:.0f}s | 赞{stat.get("digg_count",0)} | {desc[:35]}')

    mp4 = f'{MEDIA}/{aweme_id}.mp4'
    jpg = f'{MEDIA}/{aweme_id}.jpg'
    mp3 = f'{MEDIA}/{aweme_id}.mp3'
    md = f'{NOTES}/{idx:02d}_{aweme_id}.md'

    # ---- 视频 ----
    # 抖音 CDN 的 play_addr 签名 URL 会过期/被限流(403),
    # 每次从 TikHub 重新拉一个新 URL 通常能换到未受限的 CDN 主机。
    size = 0
    gear = 'default'
    last_err = None
    for attempt in range(4):
        try:
            if attempt == 0 and vid.get('bit_rate'):
                url, gear = pick_video_url(vid)
            else:
                url = get_direct_url(aweme_id)
                gear = 'refresh'
                time.sleep(3)
            if not url:
                raise RuntimeError('拿不到直链')
            size = download(url, mp4, tag=f'{gear}{attempt}')
            log(f'  ↓ 视频 {size/1024/1024:.1f}MB [{gear}]')
            break
        except Exception as e:
            last_err = e
            log(f'  ⚠️ 下载尝试 {attempt+1}/4 失败: {str(e)[:90]}')
    if not size:
        log(f'  ❌ 视频下载失败: {str(last_err)[:120]}')
        return None

    # ---- 封面 ----
    cover_ok = False
    try:
        curl = vid.get('cover', {}).get('url_list', [])
        if curl:
            download(curl[0], jpg, referer=False)
            cover_ok = os.path.getsize(jpg) > 1000
            log(f'  🖼 封面 {os.path.getsize(jpg)} bytes')
    except Exception as e:
        log(f'  ⚠️ 封面失败: {str(e)[:90]}')

    # ---- 转录(从原片抽音频) ----
    transcript = ''
    try:
        if extract_audio(mp4, mp3):
            parts = split_audio(mp3, f'{MEDIA}/{aweme_id}')
            texts = []
            for i, p in enumerate(parts):
                try:
                    tt = sf_transcribe(p)
                    texts.append(tt)
                    log(f'  🎤 段 {i+1}/{len(parts)}: {len(tt)} 字符')
                except Exception as e:
                    log(f'  ❌ 段 {i+1} 转录失败: {str(e)[:90]}')
            transcript = ''.join(texts)
            os.remove(mp3)
            for p in parts:
                if os.path.exists(p):
                    os.remove(p)
    except Exception as e:
        log(f'  ❌ 音频处理失败: {str(e)[:100]}')

    if len(transcript) < 50:
        log(f'  ❌ 转录过短 ({len(transcript)}),跳过笔记')
        return None
    log(f'  📝 转录总 {len(transcript)} 字符')

    # ---- 压缩到 720p(4K 原片飞书里播不动)。必须在转录之后做,
    #      否则原片被删,后面 extract_audio 就找不到文件了 ----
    embed_file = mp4
    try:
        t0 = time.time()
        embed_file = compress_video(mp4, f'{MEDIA}/{aweme_id}_720p.mp4')
        if embed_file != mp4:
            log(f'  🎞 压到 720p: {os.path.getsize(embed_file)/1024/1024:.1f}MB '
                f'({time.time()-t0:.0f}s)')
            os.remove(mp4)
        else:
            log(f'  🎞 原片已够小,直接用')
    except Exception as e:
        log(f'  ⚠️ 压缩失败,用原片: {str(e)[:90]}')

    # ---- 笔记 ----
    # 关键:LLM 返回后必须校验"逐字稿段"是否完整。
    # MiniMax-M3 推理与正文同处一个 content 字段,一旦推理吃满 max_tokens
    # 就会被截断,正文可能整段丢失(历史上出现过"笔记 269 字符"的空文档);
    # 即使正文开头还在,逐字稿尾部也可能断在半句话(覆盖率只有 54%)。
    # 所以校验必须针对逐字稿段本身,而不是笔记总长度。
    note = ''
    for attempt in range(3):
        try:
            # max_tokens 递增:第一次 32000 不够时(推理+正文+逐字稿),
            # 第二次给 48000,第三次给 64000。逐字稿被截断比不写更严重。
            mt = [32000, 48000, 64000][attempt]
            raw = llm(NOTE_PROMPT.format(transcript=transcript), max_tokens=mt)
        except Exception as e:
            log(f'  ❌ LLM 失败: {str(e)[:150]}')
            return None
        note = strip_think(raw)
        ok, why = transcript_complete(note, len(transcript))
        if ok:
            break
        log(f'  ⚠️ 逐字稿不完整({why}),重试 {attempt+1}/3')
        note = ''
    if not note:
        log(f'  ❌ 三次都拿不到完整逐字稿,跳过(不生成残缺文档)')
        return None
    if not note.startswith('#'):
        note = f'# {desc}\n\n' + note

    meta = (f"> **UP 主**: {author} | **时长**: {dur:.0f} 秒 | **赞**: {stat.get('digg_count',0)}"
            f" | **藏**: {stat.get('collect_count',0)} | **评**: {stat.get('comment_count',0)}"
            f" | **享**: {stat.get('share_count',0)}\n"
            f"> **视频**: https://www.douyin.com/video/{aweme_id}\n"
            f"> **原标题**: {desc}\n\n---\n\n")
    with open(md, 'w') as f:
        f.write(meta + note)
    log(f'  ✅ 笔记 {len(meta + note)} 字符')

    # ---- 飞书 ----
    token = lark_import(md, f'{author} - {desc[:38]}')
    if not token:
        log('  ❌ docx 导入失败(本地已存)')
        return None
    log(f'  📄 docx: {token}')

    if cover_ok:
        ok = media_insert(token, jpg, 'image', '视频封面', width=400)
        log(f'  🖼 封面插入 {"✅" if ok else "❌"}')

    ok = media_insert(token, embed_file, 'file', '原视频')
    log(f'  🎬 视频插入 {"✅" if ok else "❌"}')

    if not KEEP_MEDIA:
        for p in (mp4, embed_file):
            if os.path.exists(p):
                os.remove(p)
        if os.path.exists(jpg):
            os.remove(jpg)
    shutil.rmtree(mp4 + f'.parts_{gear}', ignore_errors=True)
    shutil.rmtree(mp4 + '.parts', ignore_errors=True)

    return {'aweme_id': aweme_id, 'desc': desc, 'duration': dur,
            'digg': stat.get('digg_count', 0), 'md': md, 'feishu': token,
            'transcript_len': len(transcript), 'cover': cover_ok,
            'video_embedded': ok, 'video_mb': round(size / 1024 / 1024, 1)}


def main():
    with open(VIDEOS_JSON) as f:
        videos = json.load(f)
    videos.sort(key=lambda v: v.get('create_time', 0), reverse=True)

    # 断点续跑:已完成的 aweme_id 跳过
    results = []
    if os.path.exists(f'{WORK}/results.json'):
        try:
            results = json.load(open(f'{WORK}/results.json'))
            done = {r['aweme_id'] for r in results}
            # BATCH_REDO 指定要强制重跑的 aweme_id(逗号分隔):
            # 这些条目从 done 里移除并从 results 里剔除,让它们被重新处理。
            redo = {x.strip() for x in os.environ.get('BATCH_REDO', '').split(',') if x.strip()}
            if redo:
                log(f'强制重跑: {len(redo)} 个')
                results = [r for r in results if r['aweme_id'] not in redo]
                done = {r['aweme_id'] for r in results}
            if done:
                log(f'断点续跑:已跳过 {len(done)} 个已完成')
                videos = [v for v in videos if v['aweme_id'] not in done]
        except Exception:
            results = []

    log(f'开始处理 {len(videos)} 个视频 → folder={FOLDER_TOKEN}')
    for i, v in enumerate(videos, 1):
        try:
            r = process(v, i, len(videos))
            if r:
                results.append(r)
        except Exception as e:
            log(f'  ❌ 异常: {str(e)[:200]}')
        with open(f'{WORK}/results.json', 'w') as f:
            json.dump(results, f, ensure_ascii=False, indent=2)

    log(f'\n🎉 完成 {len(results)}/{len(videos) + len(results)}')
    for r in results:
        print(f'  {r["feishu"] or "FAIL":<28} 🖼{int(r["cover"])} 🎬{int(r["video_embedded"])} {r["desc"][:40]}')


if __name__ == '__main__':
    main()
