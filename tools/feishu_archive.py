#!/usr/bin/env python3
"""飞书 docx 归档的通用工具:核验 + 删旧版 + 列目录。

批量归档后必然出现"重跑留下新旧两份"的情况,需要一个统一的收尾工具。

## 关键坑(踩过的)

### 1. 删文档的端点

正确的删法是 **`DELETE /open-apis/drive/v1/files/{file_token}?type=docx`**。

写成 `DELETE /open-apis/drive/v1/files/{file_token}/type/docx` 会返回
`404 page not found` —— 那是网关的路由错误,不是飞书的业务错误,
看起来像"文档不存在"但其实是 URL 拼错了。别被它误导。

```python
r = requests.delete(
    f'https://open.feishu.cn/open-apis/drive/v1/files/{tok}',
    headers=H, params={'type': 'docx'})
```

### 2. 文档内容在不同的 key

普通段落是 `text.elements`,但各级标题是 `heading1..9.elements` —— 每个级别一个 key。
只读 `text` 会漏掉所有标题,而标题正是逐字稿段的定位锚点。

```python
TEXT_KEYS = ['text', 'heading1', 'heading2', 'heading3', 'heading4',
             'heading5', 'heading6', 'heading7', 'heading8', 'heading9',
             'quote', 'bullet', 'ordered', 'todo', 'callout']
```

### 3. 块是平铺的,要递归走 children 才是文档顺序

### 4. 删除前必须验新文档

`delete_old.py` 默认会先核验新文档(文本/图/视频),不合格就保留旧的。

用法:
    python3 feishu_archive.py verify --manifest results.json
    python3 feishu_archive.py list --manifest results.json
    python3 feishu_archive.py prune --manifest results.json --yes
"""
import os
import re
import sys
import json
import argparse
import requests

FOLDERS = {
    # 常用归档目录
    'yari': 'X3nPft9wzlnMy5dpWhUch8oHnyd',
}

TEXT_KEYS = ['text', 'heading1', 'heading2', 'heading3', 'heading4',
             'heading5', 'heading6', 'heading7', 'heading8', 'heading9',
             'quote', 'bullet', 'ordered', 'todo', 'callout']

HEADING_PREFIX = {
    'text': '', 'heading1': '# ', 'heading2': '## ', 'heading3': '### ',
    'heading4': '#### ', 'heading5': '##### ', 'heading6': '###### ',
    'quote': '> ', 'bullet': '- ', 'ordered': '1. ',
}


def get_env():
    """读 .env 里的飞书凭证。"""
    env = {}
    path = os.environ.get('HERMES_ENV', '/home/suonian/.hermes/.env')
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                env[k.strip()] = v.strip().strip('"\'')
    return env


class Feishu:
    def __init__(self):
        env = get_env()
        r = requests.post(
            'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
            json={'app_id': env['FEISHU_APP_ID'],
                  'app_secret': env['FEISHU_APP_SECRET']})
        self.token = r.json()['tenant_access_token']
        self.H = {'Authorization': f'Bearer {self.token}'}

    def blocks(self, tok):
        items = []
        page = None
        while True:
            params = {'page_size': 500, 'document_revision_id': -1}
            if page:
                params['page_token'] = page
            d = requests.get(
                f'https://open.feishu.cn/open-apis/docx/v1/documents/{tok}/blocks',
                headers=self.H, params=params).json()
            data = d.get('data', {})
            items.extend(data.get('items', []))
            if not data.get('has_more'):
                break
            page = data.get('page_token')
        return items

    def stats(self, tok):
        """返回 (文本字符数, 图片块数, 视频块数, 逐字稿段长度, 逐字稿结尾完整)。"""
        items = self.blocks(tok)
        by_id = {b['block_id']: b for b in items}
        root = items[0] if items else {}
        paras = []

        def block_text(b):
            for k in TEXT_KEYS:
                el = (b.get(k) or {}).get('elements') or []
                if el:
                    return ''.join(e.get('text_run', {}).get('content', '') for e in el)
            return ''

        def walk(bid):
            b = by_id.get(bid)
            if not b:
                return
            t = block_text(b)
            if t.strip():
                paras.append((b.get('block_type'), t))
            for c in (b.get('children') or []):
                walk(c)

        for c in (root.get('children') or []):
            walk(c)

        body = '\n'.join(t for _, t in paras)
        seg = ''
        # 标题写法不固定:「## 完整转录（已修正）」「### 完整转录」「## 二、完整转录」
        # 都要认,所以只要求标题块里含关键词。
        for i, (bt, t) in enumerate(paras):
            if bt in (3, 4, 5, 6, 7, 8, 9, 10, 11) and re.search(r'完整转录|逐字稿|口播原文', t):
                seg = '\n'.join(x for _, x in paras[i + 1:])
                break
        # 结尾判定要剥掉尾部空白和表情,否则"我们下期见。😊"会被误判成截断
        tail = re.sub(r'[\s\U0001F300-\U0001FAFF\U00002600-\U000027BF️]+$', '', seg.rstrip())
        return {
            'chars': len(body),
            'img': sum(1 for b in items if b.get('block_type') == 27),
            'vid': sum(1 for b in items if b.get('block_type') == 23),
            'seg': len(seg),
            'seg_ok': bool(re.search(r'[。！？」）\.]$', tail)) if seg else False,
            'has_seg': bool(seg),
            'tail': seg.rstrip()[-60:],
        }

    def folder_files(self, folder):
        out = []
        page = None
        while True:
            params = {'folder_token': folder, 'page_size': 100}
            if page:
                params['page_token'] = page
            d = requests.get('https://open.feishu.cn/open-apis/drive/v1/files',
                             headers=self.H, params=params).json().get('data', {})
            out.extend(d.get('files', []))
            if not d.get('has_more'):
                break
            page = d.get('page_token')
        return out

    def delete_doc(self, tok):
        """删 docx。端点是 files/{token}?type=docx,不是 files/{token}/type/docx。"""
        r = requests.delete(f'https://open.feishu.cn/open-apis/drive/v1/files/{tok}',
                            headers=self.H, params={'type': 'docx'})
        return r.status_code == 200, r.text[:120]

    def move(self, tok, folder):
        r = requests.post(f'https://open.feishu.cn/open-apis/drive/v1/files/{tok}/move',
                          headers=self.H, json={'type': 'docx', 'folder_token': folder})
        return r.status_code == 200


def load_manifest(path):
    rs = json.load(open(path))
    return rs, {r['feishu'] for r in rs if r.get('feishu')}


def cmd_verify(args):
    fz = Feishu()
    rs, keep = load_manifest(args.manifest)
    folder = args.folder or FOLDERS.get(args.name)
    bad = []
    print(f'{"":2} {"aweme_id":<20} {"文本":>6} {"逐字稿":>7} {"图":>2} {"视":>2} {"尾":>3} 判定')
    print('-' * 90)
    for r in sorted(rs, key=lambda x: -x.get('digg', 0)):
        tok = r.get('feishu')
        if not tok:
            print(f'   {r["aweme_id"]:<20} 无 token')
            bad.append(r['aweme_id'])
            continue
        s = fz.stats(tok)
        issues = []
        if s['chars'] < 1000:
            issues.append('正文过短/为空')
        if not s['has_seg']:
            issues.append('无逐字稿段')
        elif not s['seg_ok']:
            issues.append('逐字稿尾部截断')
        if s['img'] != 1:
            issues.append(f'封面{s["img"]}≠1')
        if s['vid'] != 1:
            issues.append(f'视频{s["vid"]}≠1')
        if issues:
            bad.append(r['aweme_id'])
        print(f'{"✅" if not issues else "❌"} {r["aweme_id"]:<20} {s["chars"]:>6} {s["seg"]:>7} '
              f'{s["img"]:>2} {s["vid"]:>2} {"✅" if s["seg_ok"] else "⚠️":>3} '
              f'{"OK" if not issues else " / ".join(issues)}')
    print('-' * 90)
    print(f'总 {len(rs)} | ✅ {len(rs) - len(bad)} | ❌ {len(bad)}')
    if bad:
        print(f'需处理: {bad}')
    if folder:
        files = fz.folder_files(folder)
        print(f'\n目录 {len(files)} 个文件; 清单 {len(keep)} 个')
        extra = [x for x in files if x['token'] not in keep]
        if extra:
            print(f'⚠️ 多余 {len(extra)} 个(旧版/重复):')
            for x in extra:
                print(f'   {x["token"]}  {x.get("name","")[:56]}')
    return 1 if bad else 0


def cmd_prune(args):
    """删目录里不在清单中的文档(旧版/重复)。"""
    fz = Feishu()
    _, keep = load_manifest(args.manifest)
    folder = args.folder or FOLDERS.get(args.name)
    files = fz.folder_files(folder)
    extra = [x for x in files if x['token'] not in keep]
    print(f'目录 {len(files)} | 清单 {len(keep)} | 待删 {len(extra)}')
    for x in extra:
        s = fz.stats(x['token'])
        print(f'  {x["token"]}  文本{s["chars"]:>6} 图{s["img"]} 视频{s["vid"]}  {x.get("name","")[:50]}')
    if not extra:
        print('无需清理')
        return 0
    if not args.yes:
        print('\n加 --yes 执行删除')
        return 1
    for x in extra:
        ok, msg = fz.delete_doc(x['token'])
        print(f'  {"🗑" if ok else "❌"} {x["token"]} {msg if not ok else ""}')
    return 0


def cmd_list(args):
    fz = Feishu()
    rs, keep = load_manifest(args.manifest)
    folder = args.folder or FOLDERS.get(args.name)
    files = fz.folder_files(folder)
    names = {x['token']: x.get('name', '') for x in files}
    print(f'{"":2} {"aweme_id":<20} {"token":<28} 标题')
    for r in sorted(rs, key=lambda x: -x.get('digg', 0)):
        tok = r.get('feishu')
        in_dir = '✓' if tok in names else '✗'
        print(f'{in_dir} {r["aweme_id"]:<20} {tok:<28} {names.get(tok, r.get("desc",""))[:44]}')
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['verify', 'prune', 'list'])
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--folder')
    ap.add_argument('--name', help='常用目录别名(见 FOLDERS)')
    ap.add_argument('--yes', action='store_true', help='prune 时真正执行删除')
    args = ap.parse_args()
    return {'verify': cmd_verify, 'prune': cmd_prune, 'list': cmd_list}[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main())
