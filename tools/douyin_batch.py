#!/usr/bin/env python3
"""抖音账号/单视频全量 → 飞书 docx 笔记流水线

流程: TikHub 直链 → ffmpeg 抽音频 → 分段 SiliconFlow 转录 → MiniMax-M3 生成笔记 → 飞书 import

环境变量:
  BATCH_WORK     工作目录(默认 /tmp/vidknot/batch)
  BATCH_FOLDER   飞书目标文件夹 token
  BATCH_VIDEOS   视频 JSON 路径(元素为 TikHub aweme_detail)
"""
import os
import re
import json
import time
import subprocess
import requests
import openai

WORK = os.environ.get('BATCH_WORK', '/tmp/vidknot/batch')
VIDEOS_JSON = os.environ.get('BATCH_VIDEOS', '')
FOLDER_TOKEN = os.environ.get('BATCH_FOLDER', '')
CHUNK_SEC = 700  # 每段 ~11.7 分钟

NOTES = f'{WORK}/notes'
LOGS = f'{WORK}/logs'
AUDIO = f'{WORK}/audio'
for d in (NOTES, LOGS, AUDIO):
    os.makedirs(d, exist_ok=True)

with open('/home/suonian/.hermes/.env') as f:
    ENV = f.read()
TIKHUB_KEY = re.search(r'TIKHUB_API_KEY=(\S+)', ENV).group(1)
SF_KEY = re.search(r'SILICONFLOW_API_KEY=(\S+)', ENV).group(1)
MINIMAX_KEY = re.search(r'MINIMAX_API_KEY=(\S+)', ENV).group(1)


def log(msg):
    print(f'[{time.strftime("%H:%M:%S")}] {msg}', flush=True)


def get_direct_url(aweme_id):
    import tikhub
    client = tikhub.TikHub(api_key=TIKHUB_KEY)
    r = client.douyin_web.fetch_one_video_by_share_url(
        share_url=f'https://www.douyin.com/video/{aweme_id}')
    aweme = r.get('data', {}).get('aweme_detail', {})
    urls = aweme.get('video', {}).get('play_addr', {}).get('url_list', [])
    return urls[0] if urls else None


def download(url, out_path):
    headers = {
        'Referer': 'https://www.douyin.com/',
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                      'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36',
    }
    with requests.get(url, headers=headers, stream=True, timeout=600) as r:
        r.raise_for_status()
        with open(out_path, 'wb') as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                f.write(chunk)
    return os.path.getsize(out_path)


def extract_audio(mp4_path, mp3_path):
    subprocess.run(['ffmpeg', '-y', '-i', mp4_path, '-vn', '-ac', '1', '-ar', '16000',
                    '-b:a', '64k', mp3_path], capture_output=True, timeout=900)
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
                       capture_output=True, timeout=300)
        if os.path.exists(out):
            parts.append(out)
    return parts


def sf_transcribe(audio_path):
    with open(audio_path, 'rb') as f:
        files = {'file': (os.path.basename(audio_path), f, 'audio/mpeg')}
        data = {'model': 'FunAudioLLM/SenseVoiceSmall', 'language': 'zh'}
        headers = {'Authorization': f'Bearer {SF_KEY}'}
        r = requests.post('https://api.siliconflow.cn/v1/audio/transcriptions',
                          files=files, data=data, headers=headers, timeout=900)
    r.raise_for_status()
    return r.json().get('text', '')


def llm(prompt, max_tokens=32000):
    client = openai.OpenAI(api_key=MINIMAX_KEY,
                            base_url='https://api.minimaxi.com/v1', timeout=900)
    resp = client.chat.completions.create(
        model='MiniMax-M3',
        messages=[{'role': 'user', 'content': prompt}],
        max_tokens=max_tokens, temperature=0.3)
    return resp.choices[0].message.content or ''


def strip_think(text):
    t = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
    t = re.sub(r'^```[a-z]*\n?', '', t, flags=re.MULTILINE)
    t = re.sub(r'\n```\s*$', '', t)
    return t.strip()


def lark_import(md_path, name):
    r = subprocess.run(['/usr/local/bin/lark', 'drive', '+import',
                        '--type', 'docx', '--file', md_path,
                        '--folder-token', FOLDER_TOKEN, '--name', name, '--as', 'bot'],
                       capture_output=True, text=True, timeout=180)
    try:
        data = json.loads(r.stdout)
        if data.get('ok'):
            return data['data']['token']
    except Exception:
        pass
    return None


NOTE_PROMPT = """你是专业视频笔记助手。下面是一段短视频的完整口播转录文本。

## 任务
生成结构化 Markdown 笔记，要求：

1. **开篇"核心信息"**：用 3-5 句话说清这条视频讲什么、给谁看、核心结论
2. **"关键要点"**：5-8 条要点，每条一句话说清一个核心观点
3. **"详细内容"**：按语义拆成 3-6 个小节（用 ### 标题），还原视频的论证结构和案例
4. **"重要引用/金句"**：摘出 3-6 条有信息量的原话（必须逐字来自转录，不要改写）
5. **"专业术语/概念解释"**：解释视频里出现的 3-6 个技术/业务概念
6. **"完整转录（已修正）"**：把转录全文按语义分段整理，去掉 🎼 标记，修正明显的听写错误（如同音字、英文缩写丢失字母），不润色、不改原意、不增加任何原视频没有的内容

## 严格约束
- 只使用转录文本里出现的信息，禁止补充外部知识、禁止编造案例、禁止加入你没听到的内容
- 不确定的地方不要猜，宁可略过
- 金句必须逐字来自转录
- 英文术语、英文引语保留原文，不要翻译成中文

## 转录文本
{transcript}
"""


def process(video, idx, total):
    aweme_id = video['aweme_id']
    desc = video.get('desc', '').split('\n')[0].strip()
    stat = video.get('statistics', {})
    dur = video.get('video', {}).get('duration', 0) / 1000
    author = video.get('author', {}).get('nickname', '')

    log(f'=== [{idx}/{total}] {aweme_id} | {dur:.0f}s | 赞{stat.get("digg_count",0)} | {desc[:35]}')

    mp4 = f'{WORK}/{aweme_id}.mp4'
    mp3 = f'{AUDIO}/{aweme_id}.mp3'
    md = f'{NOTES}/{idx:02d}_{aweme_id}.md'

    try:
        url = get_direct_url(aweme_id)
        if not url:
            log('  ❌ 拿不到直链')
            return None
    except Exception as e:
        log(f'  ❌ TikHub 失败: {str(e)[:120]}')
        return None

    try:
        size = download(url, mp4)
        log(f'  ↓ 下载 {size/1024/1024:.1f}MB')
    except Exception as e:
        log(f'  ❌ 下载失败: {str(e)[:120]}')
        return None

    if not extract_audio(mp4, mp3):
        log('  ❌ 抽音频失败')
        return None
    os.remove(mp4)

    parts = split_audio(mp3, f'{AUDIO}/{aweme_id}')
    texts = []
    for i, p in enumerate(parts):
        try:
            t = sf_transcribe(p)
            texts.append(t)
            log(f'  🎤 段 {i+1}/{len(parts)}: {len(t)} 字符')
        except Exception as e:
            log(f'  ❌ 段 {i+1} 转录失败: {str(e)[:100]}')
    os.remove(mp3)
    for p in parts:
        if os.path.exists(p):
            os.remove(p)

    transcript = ''.join(texts)
    if len(transcript) < 50:
        log(f'  ❌ 转录过短 ({len(transcript)}),跳过')
        return None
    log(f'  📝 转录总 {len(transcript)} 字符')

    try:
        raw = llm(NOTE_PROMPT.format(transcript=transcript), max_tokens=32000)
    except Exception as e:
        log(f'  ❌ LLM 失败: {str(e)[:150]}')
        return None

    note = strip_think(raw)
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

    token = lark_import(md, f'{author} - {desc[:38]}')
    if token:
        log(f'  📄 飞书: https://my.feishu.cn/docx/{token}')
    else:
        log('  ⚠️ 飞书上传失败(本地已存)')

    return {'aweme_id': aweme_id, 'desc': desc, 'duration': dur,
            'digg': stat.get('digg_count', 0), 'md': md, 'feishu': token,
            'transcript_len': len(transcript)}


def main():
    with open(VIDEOS_JSON) as f:
        videos = json.load(f)
    videos.sort(key=lambda v: v.get('create_time', 0), reverse=True)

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

    log(f'\n🎉 完成 {len(results)}/{len(videos)}')
    for r in results:
        print(f'  {r["feishu"] or "FAIL":<30} {r["desc"][:45]}')


if __name__ == '__main__':
    main()
