#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小宇宙 + YouTube 指定频道每日更新监测 → 音频下载 → MLX Whisper 转文字 → AI 结构化笔记 → 飞书云盘按频道归档

功能：
  1. 读取 channels.txt（或 --channels 传入）的频道列表，同时支持：
     - 小宇宙播客频道（https://www.xiaoyuzhoufm.com/podcast/xxxx 或 24 位 ID）
     - YouTube 频道（https://www.youtube.com/@handle 或 /channel/UCxxxx）
  2. 检查每个频道当天（Asia/Shanghai）更新的单集/视频（支持 --date / --days 回溯）
  3. 自动跳过已处理过的内容（记录在 processed_episodes.json，可用 --force 强制重跑）
  4. 下载音频（YouTube 复用 youtube_to_latepost.py 的代理、3 次重试与多客户端容错）并用 mlx-whisper 转写
  5. 调用 AI 将逐字稿重构为重点突出、无大段文字墙的飞书结构化笔记（英文 YouTube 视频自动整理为中文笔记）
  6. 由 AI 按内容主题自动归入 6 大固定话题文件夹，直接在飞书云盘 `小宇宙播客笔记/<话题名>/` 下创建云文档（默认不发私信，如需私信通知可加 --send-dm）
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo


# ── 基础配置 ───────────────────────────────────────────────────────────────────

SCRIPT_DIR = Path(__file__).resolve().parent
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _load_dotenv(path: Path) -> None:
    """读取 KEY=VALUE 格式的 .env，不覆盖已存在的环境变量。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_dotenv(SCRIPT_DIR / ".env")

AI_BASE_URL = os.environ.get("XIAOYUZHOU_AI_BASE_URL", "https://api.deepseek.com/v1")
AI_API_KEY = os.environ.get("XIAOYUZHOU_AI_API_KEY", "")
AI_MODEL = os.environ.get("XIAOYUZHOU_AI_MODEL", "deepseek-chat")

LARK_CLI = os.environ.get("LARK_CLI") or shutil.which("lark-cli") or "lark-cli"
LARK_PROFILE = os.environ.get("LARK_PROFILE", "")
FEISHU_USER_OPEN_ID = os.environ.get("FEISHU_USER_OPEN_ID", "")
FEISHU_WIKI_NODE = os.environ.get("FEISHU_XIAOYUZHOU_WIKI_NODE", "")
FEISHU_ROOT_FOLDER_NAME = os.environ.get("FEISHU_XIAOYUZHOU_ROOT_FOLDER", "小宇宙播客笔记")
YT_PROXY = os.environ.get("YT_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""

DEFAULT_CHANNELS_FILE = SCRIPT_DIR / "channels.txt"
WORK_DIR_ROOT = Path(os.path.expanduser(os.environ.get("OUTPUT_DIR", str(SCRIPT_DIR / "output"))))
STATE_FILE = WORK_DIR_ROOT / "processed_episodes.json"

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
}

WHISPER_MLX_REPOS = {
    "tiny": "mlx-community/whisper-tiny-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "large": "mlx-community/whisper-large-v3-mlx",
}

PROMPT_TEMPLATE = """\
你是一位顶级的科技与商业播客主编，擅长把 1–6 小时的长播客逐字稿整理成**重点突出、条理极强、3 分钟就能扫完核心、细读又有干货的飞书云文档笔记**。

【硬性排版与可读性铁律（必须严格遵守）】
1. **严禁大段文字墙**：任何自然段或单条列表都不超过 3 行（约 80–100 字）；能用列表、子标题、表格表达的，绝不写成一整段。
2. **结论先行 + 重点加粗**：每条要点先说**核心结论（加粗）**，冒号后再补 1–2 句具体事实/数据/案例。
3. **忠实于逐字稿**：所有数据、人名、公司/产品/模型名、年份均以转写稿为准，绝不编造；口语转精炼书面语，去掉“嗯、啊、就是说”等废话和重复绕圈。
4. **去空话**：禁用“总而言之、不可否认、赋能、抓手、闭环、深刻启示”等空泛套话，只写具体判断、具体动作和具体事实。

【输出结构（严格按以下 Markdown 层级输出）】

# {title}

> **频道**：{podcast} ｜ **发布日期**：{pub_date} ｜ **原节目**：{url}

## 一、30 秒速览
- **一句话主旨**：用一句话说清这期播客到底聊透了什么问题。
- **本期嘉宾/主播**：姓名 + 核心背景（1 行以内，转写稿未提则略过）。
- **最值得记住的 3–5 个核心结论**：
  1. **结论关键词**：一句话讲清判断与依据。
  2. **结论关键词**：……

## 二、核心议题拆解（按话题分 3–6 个模块，不要按流水账）
### 1. [用具体观点或问题做标题，6–16 字]
- **核心判断**：一句话点明本节主结论。
- **关键事实与案例**：
  - **事实/案例名**：具体细节或数字（1–2 句）。
  - **事实/案例名**：……
> 「摘录 1–2 句最有信息量的嘉宾原话（保留原意，标注说话人）」

（其余议题按同样结构展开，每个议题控制在 150–300 字内，层次分明）

## 三、干货清单（提到的人名 / 产品 / 模型 / 公司 / 书单 / 关键数据）
用简洁 Markdown 表格汇总（没有则省略本节）：
| 名称 / 指标 | 类型 | 播客中的核心观点或关键信息 |
| --- | --- | --- |

## 四、反共识观点 & 争议分歧
- 提炼 2–4 条打破常规认知的观点，或主播与嘉宾之间的不同看法（每条 1–2 句，重点加粗）。

## 五、给我的行动启发
- 提炼 2–3 条具体可落地的思考或行动项（拒绝正确废话，落到具体工具、观察指标或决策参考）。

---
【节目原始信息】
所属频道：{podcast}
节目标题：{title}
发布日期：{pub_date}
节目链接：{url}
节目简介：{description}

【播客完整转写稿】
{transcript}
"""


# ── 日志与工具函数 ─────────────────────────────────────────────────────────────

_LOG_PATH: Path | None = None


def log(msg: str) -> None:
    ts = datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    if _LOG_PATH is not None:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def sanitize_filename(name: str, max_len: int = 80) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name).strip().strip(".")
    return (cleaned or "untitled")[:max_len]


def format_timestamp(seconds: float) -> str:
    ms = int((seconds - int(seconds)) * 1000)
    h, r = divmod(int(seconds), 3600)
    m, s = divmod(r, 60)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def format_duration(seconds: int | float) -> str:
    sec = int(seconds or 0)
    if sec <= 0:
        return "未知"
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h > 0:
        return f"{h}小时{m}分"
    return f"{m}分{s}秒"


def to_simplified(text: str) -> str:
    try:
        import opencc
        return opencc.OpenCC("t2s").convert(text)
    except Exception:
        return text


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"episodes": {}}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


# ── Step 1: 读取频道列表 & 抓取更新单集 ────────────────────────────────────────

def load_channels(channels_file: Path, cli_channels: list[str] | None) -> list[str]:
    raw_items: list[str] = []
    if cli_channels:
        raw_items.extend(cli_channels)
    elif channels_file.exists():
        for line in channels_file.read_text(encoding="utf-8").splitlines():
            # 去掉行内 # 注释（注意不要切掉 URL 里的内容，小宇宙链接无 fragment）
            stripped = line.split("#", 1)[0].strip()
            if stripped:
                raw_items.append(stripped)

    urls: list[str] = []
    for item in raw_items:
        item = item.strip()
        if not item:
            continue
        if re.fullmatch(r"[0-9a-fA-F]{24}", item):
            url = f"https://www.xiaoyuzhoufm.com/podcast/{item}"
        elif item.startswith("http://") or item.startswith("https://"):
            url = item
        else:
            log(f"⚠ 无法识别的频道条目，已跳过：{item}")
            continue
        if url not in urls:
            urls.append(url)
    return urls


def parse_pub_date(pub_date_str: str) -> datetime | None:
    if not pub_date_str:
        return None
    try:
        dt = datetime.fromisoformat(pub_date_str.replace("Z", "+00:00"))
        return dt.astimezone(SHANGHAI_TZ)
    except ValueError:
        return None


def is_youtube_url(url: str) -> bool:
    return bool(re.search(r"(?:youtube\.com|youtu\.be)", url, re.IGNORECASE))


def _resolve_youtube_channel_id(channel_url: str, proxy: str = "") -> tuple[str, str]:
    """从 YouTube 频道 URL 提取 (channel_id, channel_title)。"""
    import requests

    m = re.search(r"/channel/(UC[\w-]+)", channel_url)
    if m:
        return m.group(1), ""

    cid = ""
    title = ""
    proxies = {"http": proxy, "https": proxy} if proxy else None
    try:
        resp = requests.get(
            channel_url,
            headers={**HTTP_HEADERS, "Cookie": "CONSENT=YES+cb.20210328-17-p0.en+FX+667"},
            timeout=20,
            proxies=proxies,
        )
        resp.raise_for_status()
        html = resp.text

        for pat in (
            r'"externalId"\s*:\s*"(UC[\w-]+)"',
            r'"browseId"\s*:\s*"(UC[\w-]+)"',
            r'https://www\.youtube\.com/channel/(UC[\w-]+)',
        ):
            mc = re.search(pat, html)
            if mc:
                cid = mc.group(1)
                break

        mt = re.search(r'<meta property="og:title" content="([^"]+)"', html)
        if mt:
            title = mt.group(1).strip()
    except Exception:
        pass

    if not cid:
        # fallback：用 yt-dlp 解析 @handle 频道页（处理欧盟/地区同意页或 JS 壳）
        import yt_dlp

        ydl_opts: dict = {"quiet": True, "extract_flat": True, "playlistend": 1}
        if proxy:
            ydl_opts["proxy"] = proxy
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(channel_url, download=False) or {}
            cid = info.get("channel_id") or info.get("uploader_id") or ""
            if not cid.startswith("UC"):
                m2 = re.search(r"(UC[\w-]+)", info.get("channel_url") or "")
                cid = m2.group(1) if m2 else ""
            title = title or info.get("channel") or info.get("uploader") or info.get("title") or ""

    if not cid:
        raise ValueError(f"无法从页面解析 YouTube channel_id：{channel_url}")
    return cid, title


def fetch_youtube_channel_episodes(
    channel_url: str,
    proxy: str = "",
    include_shorts: bool = False,
) -> tuple[str, list[dict]]:
    """
    通过 YouTube 官方 RSS feed 抓取频道最新视频（快、稳定、自带精确 UTC 发布时间）。
    返回 (频道名, 视频列表)，结构与小宇宙单集完全统一。
    """
    import requests

    proxy = proxy or YT_PROXY
    proxies = {"http": proxy, "https": proxy} if proxy else None
    cid, fallback_title = _resolve_youtube_channel_id(channel_url, proxy=proxy)
    feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"

    resp = requests.get(feed_url, headers=HTTP_HEADERS, timeout=30, proxies=proxies)
    resp.raise_for_status()

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    root = ET.fromstring(resp.text)
    channel_title = (root.findtext("atom:title", default="", namespaces=ns) or fallback_title or "YouTube频道").strip()

    episodes: list[dict] = []
    for entry in root.findall("atom:entry", ns):
        vid = entry.findtext("yt:videoId", default="", namespaces=ns).strip()
        if not vid:
            continue
        title = entry.findtext("atom:title", default="未知标题", namespaces=ns).strip()
        link_el = entry.find("atom:link", ns)
        link_href = link_el.attrib.get("href", "") if link_el is not None else ""
        if not include_shorts and ("/shorts/" in link_href.lower() or "#shorts" in title.lower()):
            continue
        pub_raw = entry.findtext("atom:published", default="", namespaces=ns).strip()
        pub_dt = parse_pub_date(pub_raw)
        desc = entry.findtext("media:group/media:description", default="", namespaces=ns).strip()

        episodes.append({
            "source": "youtube",
            "eid": f"yt_{vid}",
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title,
            "podcast": channel_title,
            "description": desc,
            "audio_url": "",
            "duration": 0,
            "pub_dt": pub_dt,
            "pub_date_str": pub_dt.strftime("%Y-%m-%d") if pub_dt else "",
        })

    return channel_title, episodes


def fetch_any_channel_episodes(
    channel_url: str,
    proxy: str = "",
    include_shorts: bool = False,
) -> tuple[str, list[dict]]:
    """统一入口：自动识别小宇宙频道或 YouTube 频道。"""
    if is_youtube_url(channel_url):
        return fetch_youtube_channel_episodes(channel_url, proxy=proxy, include_shorts=include_shorts)
    return fetch_channel_episodes(channel_url)


def fetch_channel_episodes(channel_url: str) -> tuple[str, list[dict]]:
    """
    抓取小宇宙频道主页，返回 (频道标题, 单集列表)。
    每个单集 dict 包含 eid, url, title, podcast, description, audio_url, duration, pub_dt, pub_date_str。
    """
    import requests

    resp = requests.get(channel_url, headers=HTTP_HEADERS, timeout=30, allow_redirects=True)
    resp.raise_for_status()
    html = resp.text

    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
    if not match:
        raise ValueError(f"页面未找到 __NEXT_DATA__：{channel_url}")

    data = json.loads(match.group(1))
    podcast = data.get("props", {}).get("pageProps", {}).get("podcast", {})
    if not podcast:
        raise ValueError(f"页面未解析到 podcast 数据（请确认链接为频道主页而非单集）：{channel_url}")

    podcast_title = podcast.get("title", "未知频道")
    episodes_raw = podcast.get("episodes", []) or []

    episodes: list[dict] = []
    for ep in episodes_raw:
        eid = ep.get("eid", "")
        if not eid:
            continue
        pub_dt = parse_pub_date(ep.get("pubDate", ""))
        audio_url = (
            (ep.get("enclosure") or {}).get("url")
            or ((ep.get("media") or {}).get("source") or {}).get("url")
            or ""
        )
        if not audio_url and ep.get("mediaKey"):
            mk = ep["mediaKey"]
            audio_url = mk if mk.startswith("http") else f"https://media.xyzcdn.net/{mk}"

        episodes.append({
            "source": "xiaoyuzhou",
            "eid": eid,
            "url": f"https://www.xiaoyuzhoufm.com/episode/{eid}",
            "title": ep.get("title", "未知标题"),
            "podcast": podcast_title,
            "description": ep.get("description") or ep.get("shownotes") or "",
            "audio_url": audio_url,
            "duration": ep.get("duration", 0),
            "pub_dt": pub_dt,
            "pub_date_str": pub_dt.strftime("%Y-%m-%d") if pub_dt else "",
        })

    return podcast_title, episodes


def get_episode_audio_fallback(episode_url: str) -> str:
    """当频道页未带音频直链时，从单集页补充提取。"""
    import requests

    resp = requests.get(episode_url, headers=HTTP_HEADERS, timeout=30)
    resp.raise_for_status()
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', resp.text, re.DOTALL)
    if match:
        data = json.loads(match.group(1))
        ep = data.get("props", {}).get("pageProps", {}).get("episode", {})
        url = (ep.get("enclosure") or {}).get("url") or ep.get("mediaKey") or ""
        if url and not url.startswith("http"):
            url = f"https://media.xyzcdn.net/{url}"
        return url
    return ""


# ── Step 2: 下载音频 ───────────────────────────────────────────────────────────

def download_youtube_audio(ep: dict, output_dir: Path, proxy: str = "") -> Path:
    """复用 youtube_to_latepost.py 的 YouTube 下载与容错逻辑（代理 + 3次重试 + 多客户端切换）。"""
    import yt_dlp

    output_dir.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_filename(f"{ep['podcast']}_{ep['title']}")
    audio_path = output_dir / f"{safe_name}.mp3"

    if audio_path.exists() and audio_path.stat().st_size > 0:
        log(f"  复用已有音频：{audio_path.name}")
        return audio_path

    opts: dict = {
        "quiet": True,
        "noplaylist": True,
        "format": "bestaudio/best",
        "outtmpl": str(output_dir / f"{safe_name}.%(ext)s"),
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
        ],
    }
    eff_proxy = proxy or YT_PROXY
    if eff_proxy:
        opts["proxy"] = eff_proxy

    log(f"  下载 YouTube 音频（yt-dlp）：{ep['url']}")
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([ep["url"]])
            break
        except Exception as e:
            last_err = e
            if attempt < 3:
                log(f"  下载失败（{e}），2 秒后重试（{attempt}/3）…")
                time.sleep(2)
    else:
        log(f"  重试 3 次仍失败（{last_err}），尝试切换播放器客户端 …")
        opts_fallback = dict(opts)
        opts_fallback["extractor_args"] = {"youtube": {"player_client": ["visionos", "web", "tv"]}}
        with yt_dlp.YoutubeDL(opts_fallback) as ydl:
            ydl.download([ep["url"]])

    if not audio_path.exists():
        raise FileNotFoundError(f"YouTube 音频下载后未找到 mp3：{audio_path}")
    log(f"  ✓ 音频已保存：{audio_path.name} ({audio_path.stat().st_size / 1024 / 1024:.1f} MB)")
    return audio_path


def download_audio(ep: dict, output_dir: Path, proxy: str = "") -> Path:
    if ep.get("source") == "youtube":
        return download_youtube_audio(ep, output_dir, proxy=proxy)

    import requests

    output_dir.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_filename(f"{ep['podcast']}_{ep['title']}")
    audio_path = output_dir / f"{safe_name}.mp3"

    if audio_path.exists() and audio_path.stat().st_size > 0:
        log(f"  复用已有音频：{audio_path.name}")
        return audio_path

    audio_url = ep.get("audio_url") or get_episode_audio_fallback(ep["url"])
    if audio_url and audio_url.startswith("http"):
        log(f"  直链下载音频：{audio_url[:80]}…")
        ext = os.path.splitext(audio_url.split("?")[0])[-1].lower() or ".mp3"
        raw_path = audio_path if ext == ".mp3" else output_dir / f"{safe_name}{ext}"

        with requests.get(audio_url, headers=HTTP_HEADERS, stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(raw_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)

        if raw_path != audio_path:
            log("  ffmpeg 转换为 mp3 …")
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(raw_path), "-q:a", "2", str(audio_path)],
                check=True,
                capture_output=True,
            )
            raw_path.unlink(missing_ok=True)

        log(f"  ✓ 音频已保存：{audio_path.name} ({audio_path.stat().st_size / 1024 / 1024:.1f} MB)")
        return audio_path

    log("  直链不可用，fallback 使用 yt-dlp 下载 …")
    import yt_dlp

    opts = {
        "quiet": True,
        "format": "bestaudio/best",
        "outtmpl": str(output_dir / f"{safe_name}.%(ext)s"),
        "noplaylist": True,
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([ep["url"]])

    if not audio_path.exists():
        raise FileNotFoundError(f"yt-dlp 下载后未找到 mp3：{audio_path}")
    log(f"  ✓ 音频已保存：{audio_path.name}")
    return audio_path


# ── Step 3: 音频转文字（MLX Whisper） ──────────────────────────────────────────

def transcribe(
    audio_path: Path,
    model_size: str = "medium",
    language: str | None = None,
    source: str = "xiaoyuzhou",
) -> tuple[str, list]:
    import mlx_whisper

    repo = WHISPER_MLX_REPOS.get(model_size, WHISPER_MLX_REPOS["medium"])
    log(f"  MLX Whisper 转录中（模型：{model_size}）…")
    kwargs: dict = {
        "path_or_hf_repo": repo,
        "language": language,
        "verbose": False,
    }
    if source == "xiaoyuzhou" or language == "zh":
        kwargs["initial_prompt"] = "以下是一期中文播客节目的逐字稿，使用简体中文。"

    result = mlx_whisper.transcribe(str(audio_path), **kwargs)
    detected = result.get("language", "未知")
    log(f"  ✓ 转录完成，检测语言：{detected}")

    need_t2s = detected in ("zh", "yue") or source == "xiaoyuzhou"
    segment_list = [
        SimpleNamespace(
            start=seg["start"],
            end=seg["end"],
            text=to_simplified(seg["text"].strip()) if need_t2s else seg["text"].strip(),
        )
        for seg in result.get("segments", [])
        if seg.get("text", "").strip()
    ]
    full_text = "\n".join(seg.text for seg in segment_list)
    return full_text, segment_list


def save_srt(segment_list: list, output_path: Path) -> None:
    with open(output_path, "w", encoding="utf-8") as f:
        for i, seg in enumerate(segment_list, 1):
            f.write(f"{i}\n")
            f.write(f"{format_timestamp(seg.start)} --> {format_timestamp(seg.end)}\n")
            f.write(f"{seg.text.strip()}\n\n")


# ── Step 4: AI 重构为结构化知识库笔记 ──────────────────────────────────────────

YT_FILTER_PROMPT = """\
你是硅谷科技与 AI 领域的资深选题主编。下面是一批当天新发布的 YouTube 视频（含频道名、标题、简介）。
请帮我筛选出**值得花时间转写并整理进知识库**的高价值视频，过滤掉无关内容。

【保留标准（满足其一即保留）】
1. 访谈或深度聚焦**硅谷大佬、头部科技/AI 公司创始人、CEO、核心高管或顶级科学家**（例如 NVIDIA、OpenAI、Anthropic、Google DeepMind、Meta、Microsoft、Apple、Tesla、xAI、Amazon、SpaceX、头部 AI 独角兽创始人、红杉/a16z/YC 等顶级 VC 核心合伙人、知名 AI 学者）。
2. 深度报道或深度分析**头部 AI 公司、芯片/算力、硅谷科技巨头的关键事件与产业趋势**（例如 60 Minutes 关于 Anthropic、Nvidia 芯片等重磅调查报道）。

【跳过标准（满足其一即跳过）】
1. 娱乐明星、歌手、体育人物、普通小人物或非科技/AI 领域的访谈（如流行歌手、传统行业小人物、社会八卦、纯政治/烟草等非科技议题）。
2. 明显是几分钟以内的预告片、花絮、纯广告或无实质干货的短视频切片。

请严格输出一个 JSON 数组（不要输出任何其他文字），每条包含 id、keep（true/false）、reason（15字以内简短理由）：
[{{"id": "yt_xxx", "keep": true, "reason": "深度报道 Anthropic 与 AI 诉讼"}}]

待筛选视频列表：
{items}
"""


def ai_chat(prompt: str, max_tokens: int = 8192) -> str:
    """统一 AI 调用：支持 OpenAI 兼容接口（如阿里云百炼）与 Anthropic 兼容接口。"""
    if not AI_API_KEY:
        raise RuntimeError("未配置 XIAOYUZHOU_AI_API_KEY")

    base = AI_BASE_URL.rstrip("/")
    if "/compatible-mode" in base or base.endswith("/v1"):
        import requests

        url = f"{base}/chat/completions"
        headers = {
            "Authorization": f"Bearer {AI_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": AI_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
        }
        resp = requests.post(url, headers=headers, json=payload, timeout=300)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        if choice.get("finish_reason") == "length":
            log("  ⚠ AI 输出达到 max_tokens 上限，内容可能略有截断")
        content = (choice.get("message") or {}).get("content") or ""
        return content.strip()

    import anthropic

    client = anthropic.Anthropic(api_key=AI_API_KEY, base_url=AI_BASE_URL)
    message = client.messages.create(
        model=AI_MODEL,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )
    if message.stop_reason == "max_tokens":
        log("  ⚠ AI 输出达到 max_tokens 上限，内容可能略有截断")
    return "".join(b.text for b in message.content if getattr(b, "type", "") == "text").strip()


def filter_youtube_episodes(episodes: list[dict]) -> list[dict]:
    """用 AI 对 YouTube 候选视频做预筛：只保留硅谷大佬访谈与头部 AI/科技深度内容。"""
    yt_eps = [ep for ep in episodes if ep.get("source") == "youtube"]
    if not yt_eps:
        return episodes

    items_text = "\n\n".join(
        f"- id: {ep['eid']}\n"
        f"  频道: {ep['podcast']}\n"
        f"  标题: {ep['title']}\n"
        f"  简介: {(ep.get('description') or '（无）')[:260].replace(chr(10), ' ')}"
        for ep in yt_eps
    )
    log(f"正在用 AI 预筛 {len(yt_eps)} 条 YouTube 候选视频（仅保留硅谷大佬/头部 AI 科技内容）…")
    try:
        raw = ai_chat(YT_FILTER_PROMPT.format(items=items_text), max_tokens=4096)
        decisions = {d["id"]: d for d in json.loads(raw[raw.index("["): raw.rindex("]") + 1])}
    except Exception as e:
        log(f"⚠ YouTube AI 预筛调用失败（{e}），将保留全部候选视频继续处理")
        return episodes

    kept: list[dict] = []
    for ep in episodes:
        if ep.get("source") != "youtube":
            kept.append(ep)
            continue
        dec = decisions.get(ep["eid"])
        if dec is None or dec.get("keep", True):
            reason = (dec or {}).get("reason", "保留")
            log(f"  [保留] 《{ep['podcast']}》{ep['title']} —— {reason}")
            kept.append(ep)
        else:
            reason = dec.get("reason", "不符合筛选标准")
            log(f"  [跳过-AI预筛] 《{ep['podcast']}》{ep['title']} —— {reason}")
    return kept


TOPIC_CATEGORIES: list[tuple[str, str]] = [
    ("大模型与AI前沿", "基础大模型、Scaling、AI4S、安全对齐、论文突破与底层技术路线"),
    ("AI应用与Agent", "AI 编程、Agent 工作流、AIGC 内容产品、企业或消费级 AI 应用落地"),
    ("芯片算力与硬科技", "英伟达、半导体芯片、具身智能/机器人、自动驾驶、电动车、航天与能源"),
    ("科技巨头与商业战略", "科技大厂竞争、出海、商业模式、组织与用人变革、财报与行业格局"),
    ("创业投资与人物访谈", "创始人成长史、VC 投资视角、创业实战、非共识思考与深度人物对话"),
    ("人文社科与跨界视野", "AI 监管诉讼、地缘科技博弈、教育、文化、书影音与非科技跨界内容"),
]
DEFAULT_TOPIC = "科技巨头与商业战略"

TOPIC_CLASSIFY_PROMPT = """\
请根据下面的播客/视频信息与笔记摘要，将其严格归类到以下 6 个固定话题之一（只能选最贴切的一个）：

{categories}

【节目信息】
频道：{podcast}
标题：{title}
笔记摘要：
{excerpt}

只输出最终的话题名称（必须与上面 6 个名称一字不差），不要输出任何标点、序号或解释。
"""


def classify_episode_topic(ep: dict, article: str) -> str:
    """调用 AI 将节目归类到 6 个固定话题之一。"""
    valid_names = [name for name, _ in TOPIC_CATEGORIES]
    cat_lines = "\n".join(f"- {name}：{desc}" for name, desc in TOPIC_CATEGORIES)
    prompt = TOPIC_CLASSIFY_PROMPT.format(
        categories=cat_lines,
        podcast=ep["podcast"],
        title=ep["title"],
        excerpt=article[:1500],
    )
    try:
        raw = ai_chat(prompt, max_tokens=1024).strip()
        for name in valid_names:
            if name in raw:
                log(f"  ✓ AI 话题归类：{name}")
                return name
        log(f"  ⚠ AI 话题返回未命中固定列表（{raw[:40]}），使用默认话题：{DEFAULT_TOPIC}")
    except Exception as e:
        log(f"  ⚠ AI 话题归类失败（{e}），使用默认话题：{DEFAULT_TOPIC}")
    return DEFAULT_TOPIC


def ai_restructure(ep: dict, transcript: str) -> str:
    log(f"  AI 重构结构化知识库笔记中（模型：{AI_MODEL}）…")
    prompt = PROMPT_TEMPLATE.format(
        podcast=ep["podcast"],
        title=ep["title"],
        pub_date=ep["pub_date_str"] or "未知",
        url=ep["url"],
        description=(ep.get("description") or "（无）")[:800],
        transcript=transcript,
    )
    text = ai_chat(prompt, max_tokens=16000)
    if not text:
        raise RuntimeError("AI 返回为空")
    log(f"  ✓ AI 重构完成（{len(text)} 字）")
    return text


def extract_brief_highlights(article: str, max_chars: int = 420) -> str:
    """从知识库笔记中提取开头简介或前几条核心观点，用于飞书机器人私信预览。"""
    lines = [ln.strip() for ln in article.splitlines() if ln.strip()]
    picked: list[str] = []
    total = 0
    for ln in lines:
        if ln.startswith("#"):
            continue
        if ln.startswith(("-", "*", "•", "1.", "2.", "3.")):
            picked.append(ln)
            total += len(ln)
            if len(picked) >= 4 or total >= max_chars:
                break
    if not picked:
        plain = " ".join(ln for ln in lines if not ln.startswith("#"))
        return plain[:max_chars] + ("…" if len(plain) > max_chars else "")
    text = "\n".join(picked)
    return text[:max_chars] + ("…" if len(text) > max_chars else "")


# ── Step 5: 创建飞书文档 & 机器人私信推送 ──────────────────────────────────────

def _parse_doc_result(stdout: str) -> tuple[str, str]:
    """从 lark-cli docs +create 输出中提取 (doc_token, doc_url)。"""
    doc_token = ""
    doc_url = ""
    try:
        data = json.loads(stdout)
        # 兼容嵌套结构
        payload = data.get("data", data) if isinstance(data, dict) else {}
        doc_token = (
            payload.get("document_id")
            or payload.get("doc_token")
            or payload.get("obj_token")
            or payload.get("token")
            or ""
        )
        doc_url = payload.get("url") or payload.get("doc_url") or ""
    except json.JSONDecodeError:
        pass

    if not doc_url:
        m_url = re.search(r"https://[^\s\"'<>]+/(?:docx|wiki)/[A-Za-z0-9]+", stdout)
        if m_url:
            doc_url = m_url.group(0)
    if not doc_token and doc_url:
        m_tok = re.search(r"/(?:docx|wiki)/([A-Za-z0-9]+)", doc_url)
        if m_tok:
            doc_token = m_tok.group(1)
    if not doc_url and doc_token:
        doc_url = f"https://feishu.cn/docx/{doc_token}"

    return doc_token, doc_url


def _lark_base_cmd() -> list[str]:
    cmd = [LARK_CLI]
    if LARK_PROFILE:
        cmd.extend(["--profile", LARK_PROFILE])
    return cmd


_CACHED_USER_OPEN_ID: str | None = None


def get_feishu_user_open_id() -> str:
    """获取目标用户 open_id：优先环境变量，其次从 lark-cli auth status 自动读取。"""
    global _CACHED_USER_OPEN_ID
    if FEISHU_USER_OPEN_ID:
        return FEISHU_USER_OPEN_ID
    if _CACHED_USER_OPEN_ID is not None:
        return _CACHED_USER_OPEN_ID
    try:
        res = subprocess.run(_lark_base_cmd() + ["auth", "status"], capture_output=True, text=True, timeout=15)
        if res.returncode == 0:
            data = json.loads(res.stdout)
            _CACHED_USER_OPEN_ID = data.get("userOpenId", "") or ""
            return _CACHED_USER_OPEN_ID
    except Exception:
        pass
    _CACHED_USER_OPEN_ID = ""
    return ""


def _grant_doc_access_to_user(doc_token: str) -> None:
    """当文档以 bot 身份创建时，自动授予用户 full_access 权限，确保点开可读写。"""
    user_open_id = get_feishu_user_open_id()
    if not doc_token or not user_open_id:
        return
    cmd = _lark_base_cmd() + [
        "api", "POST",
        f"/open-apis/drive/v1/permissions/{doc_token}/members",
        "--as", "bot",
        "--params", json.dumps({"type": "docx", "need_notification": False}),
        "--data", json.dumps({
            "member_type": "openid",
            "member_id": user_open_id,
            "perm": "full_access",
        }),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode == 0:
        log(f"  ✓ 已自动授予你该文档的完全访问权限（{user_open_id}）")
    else:
        log(f"  ⚠ 授予文档权限失败（可忽略或手动授权）：{res.stderr.strip() or res.stdout.strip()}")


def _get_drive_root_token() -> str:
    """获取当前用户飞书云盘根目录 token。"""
    cmd = _lark_base_cmd() + [
        "api", "GET",
        "/open-apis/drive/explorer/v2/root_folder/meta",
        "--as", "user",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"获取云盘根目录失败：{(res.stderr or res.stdout).strip()}")
    data = json.loads(res.stdout)
    token = (data.get("data") or {}).get("token", "")
    if not token:
        raise RuntimeError(f"云盘根目录返回缺少 token：{res.stdout.strip()}")
    return token


def _find_subfolder(parent_token: str, folder_name: str) -> tuple[str, str] | None:
    """在指定父文件夹下查找同名子文件夹，找到返回 (token, url)。"""
    page_token = ""
    while True:
        params: dict = {"folder_token": parent_token, "page_size": 200}
        if page_token:
            params["page_token"] = page_token
        cmd = _lark_base_cmd() + [
            "api", "GET",
            "/open-apis/drive/v1/files",
            "--as", "user",
            "--params", json.dumps(params),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            return None
        payload = (json.loads(res.stdout).get("data") or {})
        for item in payload.get("files") or []:
            if item.get("type") == "folder" and item.get("name") == folder_name:
                tok = item.get("token", "")
                url = item.get("url") or (f"https://my.feishu.cn/drive/folder/{tok}" if tok else "")
                return tok, url
        if not payload.get("has_more"):
            break
        page_token = payload.get("next_page_token") or ""
        if not page_token:
            break
    return None


def ensure_feishu_folder(folder_name: str, parent_token: str) -> tuple[str, str]:
    """确保 parent_token 下存在名为 folder_name 的文件夹，不存在则创建，返回 (token, url)。"""
    existing = _find_subfolder(parent_token, folder_name)
    if existing:
        return existing

    cmd = _lark_base_cmd() + [
        "api", "POST",
        "/open-apis/drive/v1/files/create_folder",
        "--as", "user",
        "--data", json.dumps({"name": folder_name, "folder_token": parent_token}),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"创建飞书文件夹《{folder_name}》失败：{(res.stderr or res.stdout).strip()}")
    data = json.loads(res.stdout).get("data") or {}
    tok = data.get("token", "")
    url = data.get("url") or (f"https://my.feishu.cn/drive/folder/{tok}" if tok else "")
    if not tok:
        raise RuntimeError(f"创建飞书文件夹未返回 token：{res.stdout.strip()}")
    log(f"  ✓ 已新建飞书文件夹：《{folder_name}》 -> {url}")
    return tok, url


def get_or_create_topic_folder(topic_name: str, state: dict) -> tuple[str, str]:
    """
    获取或创建 `小宇宙播客笔记/<话题名>` 飞书文件夹，返回 (folder_token, folder_url)。
    """
    folders_cache: dict = state.setdefault("feishu_topic_folders", {})
    cached = folders_cache.get(topic_name)
    if isinstance(cached, dict) and cached.get("token"):
        return cached["token"], cached.get("url", "")

    # 兼容复用已缓存的根文件夹 token
    root_info = folders_cache.get("__root__") or state.get("feishu_folders", {}).get("__root__")
    if isinstance(root_info, dict) and root_info.get("token"):
        root_folder_token = root_info["token"]
        folders_cache["__root__"] = root_info
    else:
        drive_root = _get_drive_root_token()
        root_folder_token, root_folder_url = ensure_feishu_folder(FEISHU_ROOT_FOLDER_NAME, drive_root)
        folders_cache["__root__"] = {"token": root_folder_token, "url": root_folder_url}
        save_state(state)

    tp_token, tp_url = ensure_feishu_folder(topic_name, root_folder_token)
    folders_cache[topic_name] = {"token": tp_token, "url": tp_url}
    save_state(state)
    return tp_token, tp_url


def create_feishu_doc(title: str, markdown_content: str, folder_token: str = "") -> tuple[str, str]:
    """
    创建飞书云文档，返回 (doc_url, identity_used)。
    优先 --as user（直接落在对应频道的飞书文件夹或知识库），若 user token 过期自动降级 --as bot 并自动授权给用户。
    使用 `--markdown -` 通过 stdin 传入正文，避免超长参数与路径限制。
    """
    base_cmd = _lark_base_cmd() + ["docs", "+create", "--title", title, "--markdown", "-"]
    if FEISHU_WIKI_NODE:
        user_cmd = base_cmd + ["--as", "user", "--wiki-node", FEISHU_WIKI_NODE]
    elif folder_token:
        user_cmd = base_cmd + ["--as", "user", "--folder-token", folder_token]
    else:
        user_cmd = base_cmd + ["--as", "user"]

    res = subprocess.run(
        user_cmd,
        input=markdown_content,
        capture_output=True,
        text=True,
        timeout=90,
    )
    if res.returncode == 0:
        doc_token, doc_url = _parse_doc_result(res.stdout)
        log(f"  ✓ 飞书文档已创建（user 身份）：{doc_url or res.stdout.strip()}")
        return doc_url, "user"

    err_msg = (res.stderr or res.stdout).strip()
    log(f"  ⚠ user 身份创建文档失败（{err_msg[:160]}），自动切换 bot 身份重试 …")

    bot_cmd = base_cmd + ["--as", "bot"]
    res_bot = subprocess.run(
        bot_cmd,
        input=markdown_content,
        capture_output=True,
        text=True,
        timeout=90,
    )
    if res_bot.returncode != 0:
        raise RuntimeError(f"飞书文档创建失败（bot）：{(res_bot.stderr or res_bot.stdout).strip()}")

    doc_token, doc_url = _parse_doc_result(res_bot.stdout)
    log(f"  ✓ 飞书文档已创建（bot 身份）：{doc_url or res_bot.stdout.strip()}")
    _grant_doc_access_to_user(doc_token)
    return doc_url, "bot"


def send_feishu_dm(
    ep: dict,
    doc_url: str,
    article: str,
    folder_url: str = "",
    topic_name: str = "",
) -> None:
    """发送飞书私信（优先使用 bot 身份，失败时自动降级 user 身份）。"""
    user_open_id = get_feishu_user_open_id()
    if not user_open_id:
        log("  ⚠ 未获取到用户 open_id（请确认已完成 lark-cli auth login），跳过私信通知")
        return

    highlights = extract_brief_highlights(article)
    source_tag = "YouTube" if ep.get("source") == "youtube" else "小宇宙"
    source_icon = "📺" if ep.get("source") == "youtube" else "🎧"
    lines = [
        f"**【{source_tag}今日更新】{ep['podcast']}**",
        f"**节目**：{ep['title']}",
        f"**话题**：{topic_name or DEFAULT_TOPIC}  |  **日期**：{ep['pub_date_str']}  |  **时长**：{format_duration(ep.get('duration', 0))}",
        "",
        "**核心要点预览**：",
        highlights,
        "",
    ]
    if doc_url:
        lines.append(f"📄 [打开完整知识库文档]({doc_url})")
    if folder_url:
        lines.append(f"📁 [打开「{topic_name or ep['podcast']}」话题文件夹]({folder_url})")
    lines.append(f"{source_icon} [打开原节目链接]({ep['url']})")

    md_msg = "\n".join(lines)
    idem_key = hashlib.md5(f"{ep['eid']}:{doc_url}".encode("utf-8")).hexdigest()[:32]

    for identity in ("bot", "user"):
        cmd = _lark_base_cmd() + [
            "im", "+messages-send",
            "--as", identity,
            "--user-id", user_open_id,
            "--markdown", md_msg,
            "--idempotency-key", idem_key,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode == 0:
            log(f"  ✓ 飞书私信已发送（{identity} 身份）")
            return
        err = (res.stderr or res.stdout).strip()
        if identity == "bot":
            log(f"  ⚠ bot 身份发私信失败（{err[:160]}），尝试 user 身份 …")
        else:
            raise RuntimeError(f"飞书私信发送失败：{err}")


# ── 主流程 ─────────────────────────────────────────────────────────────────────

def process_episode(
    ep: dict,
    state: dict,
    model_size: str,
    language: str | None,
    keep_audio: bool,
    upload_feishu: bool,
    send_dm: bool = False,
    proxy: str = "",
) -> dict:
    """处理单个更新单集，返回结果记录（本地与飞书均按 AI 识别的话题文件夹归档）。"""
    tmp_dir = WORK_DIR_ROOT / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    date_prefix = ep["pub_date_str"] or datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")
    safe_base = sanitize_filename(f"{date_prefix}_{ep['podcast']}_{ep['title']}")

    log(f"▶ 开始处理：《{ep['podcast']}》- {ep['title']} ({ep['pub_date_str']})")
    audio_path = download_audio(ep, tmp_dir, proxy=proxy)

    full_text, segments = transcribe(
        audio_path,
        model_size=model_size,
        language=language,
        source=ep.get("source", "xiaoyuzhou"),
    )

    try:
        article = ai_restructure(ep, full_text)
    except Exception as e:
        log(f"  ⚠ AI 重构失败（{e}），降级使用原始逐字稿推送")
        article = (
            f"# {ep['podcast']} · {ep['title']}\n\n"
            f"- 发布日期：{ep['pub_date_str']}\n"
            f"- 节目链接：{ep['url']}\n\n"
            f"## 原始逐字稿\n\n{full_text}"
        )

    topic_name = classify_episode_topic(ep, article)
    topic_dir = WORK_DIR_ROOT / sanitize_filename(topic_name)
    topic_dir.mkdir(parents=True, exist_ok=True)
    base_path = topic_dir / safe_base

    txt_path = Path(str(base_path) + ".txt")
    srt_path = Path(str(base_path) + ".srt")
    md_path = Path(str(base_path) + "_知识库.md")
    txt_path.write_text(full_text, encoding="utf-8")
    save_srt(segments, srt_path)
    md_path.write_text(article, encoding="utf-8")
    log(f"  ✓ 逐字稿、字幕与笔记已归档至本地话题目录：{topic_name}/{md_path.name}")

    doc_url = ""
    folder_url = ""
    if upload_feishu:
        folder_token = ""
        if not FEISHU_WIKI_NODE:
            try:
                folder_token, folder_url = get_or_create_topic_folder(topic_name, state)
            except Exception as e:
                log(f"  ⚠ 获取/创建话题飞书文件夹失败（{e}），将直接创建在根目录")
        doc_title = f"[{date_prefix}] 【{ep['podcast']}】{ep['title']}"
        doc_url, _ = create_feishu_doc(doc_title, article, folder_token=folder_token)
        if send_dm:
            send_feishu_dm(ep, doc_url, article, folder_url=folder_url, topic_name=topic_name)
    else:
        log("  已跳过飞书推送（--no-feishu）")

    if keep_audio and audio_path.exists():
        audio_path.rename(topic_dir / audio_path.name)
    elif audio_path.exists():
        audio_path.unlink(missing_ok=True)
        log(f"  已清理临时音频：{audio_path.name}")

    return {
        "eid": ep["eid"],
        "podcast": ep["podcast"],
        "title": ep["title"],
        "topic": topic_name,
        "pub_date": ep["pub_date_str"],
        "url": ep["url"],
        "doc_url": doc_url,
        "folder_url": folder_url,
        "md_path": str(md_path),
        "processed_at": datetime.now(SHANGHAI_TZ).isoformat(),
    }


def main() -> int:
    global _LOG_PATH

    parser = argparse.ArgumentParser(
        description="监测小宇宙指定频道今日更新，自动转写并重构为知识库文档推送到飞书。"
    )
    parser.add_argument(
        "--channels-file",
        type=Path,
        default=DEFAULT_CHANNELS_FILE,
        help=f"频道列表配置文件（默认：{DEFAULT_CHANNELS_FILE}）",
    )
    parser.add_argument(
        "--channels",
        nargs="+",
        help="命令行直接指定一个或多个小宇宙频道链接/ID（覆盖配置文件）",
    )
    parser.add_argument(
        "--date",
        default=datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d"),
        help="目标日期 YYYY-MM-DD（默认：今天 Asia/Shanghai）",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=1,
        help="检查包含目标日期在内的最近 N 天更新（默认 1 = 仅当天）",
    )
    parser.add_argument(
        "--model",
        default="medium",
        choices=list(WHISPER_MLX_REPOS.keys()),
        help="MLX Whisper 模型大小（默认 medium）",
    )
    parser.add_argument(
        "--language",
        default=None,
        help="指定语言（默认自动检测，可填 zh / en）",
    )
    parser.add_argument(
        "--keep-audio",
        action="store_true",
        help="保留下载的 mp3 音频文件（默认转写完成后清理以节省空间）",
    )
    parser.add_argument(
        "--no-feishu",
        action="store_true",
        help="仅本地转写与重构，不上传飞书",
    )
    parser.add_argument(
        "--send-dm",
        action="store_true",
        help="创建飞书文档后额外发送一条飞书私信通知（默认关闭，仅创建飞书文档）",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略已处理记录，强制重新处理并推送",
    )
    parser.add_argument(
        "--proxy",
        default="",
        help="YouTube 抓取与下载代理（如 http://127.0.0.1:7890，也可设环境变量 YT_PROXY）",
    )
    parser.add_argument(
        "--include-shorts",
        action="store_true",
        help="包含 YouTube Shorts 短视频（默认自动过滤 #shorts）",
    )
    parser.add_argument(
        "--no-yt-filter",
        action="store_true",
        help="关闭 YouTube AI 选题预筛（默认开启：仅保留硅谷大佬访谈与头部 AI/科技内容）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅检查并列出匹配的今日更新，不执行下载、转写和推送",
    )
    args = parser.parse_args()

    target_end = datetime.strptime(args.date, "%Y-%m-%d").date()
    target_start = target_end - timedelta(days=max(1, args.days) - 1)

    logs_dir = WORK_DIR_ROOT / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    _LOG_PATH = logs_dir / f"run_{args.date}.log"

    log("=" * 60)
    log(f"小宇宙频道每日转写推送任务 | 日期范围：{target_start} ~ {target_end}")
    log("=" * 60)

    channels = load_channels(args.channels_file, args.channels)
    if not channels:
        log(f"⚠ 未配置任何小宇宙频道。请在 {args.channels_file} 中添加频道链接后重试。")
        return 0

    log(f"共加载 {len(channels)} 个频道")
    state = load_state()
    processed_map: dict = state.setdefault("episodes", {})

    matched: list[dict] = []
    for ch_url in channels:
        try:
            podcast_title, episodes = fetch_any_channel_episodes(
                ch_url,
                proxy=args.proxy,
                include_shorts=args.include_shorts,
            )
            ch_hits = []
            for ep in episodes:
                pub_dt = ep.get("pub_dt")
                if not pub_dt:
                    continue
                pub_d = pub_dt.date()
                if target_start <= pub_d <= target_end:
                    if not args.force and ep["eid"] in processed_map:
                        log(f"  [跳过-已处理] 《{podcast_title}》{ep['title']} ({pub_d})")
                        continue
                    ch_hits.append(ep)
            log(f"✓ 频道《{podcast_title}》：共抓取 {len(episodes)} 集，命中 {len(ch_hits)} 集")
            matched.extend(ch_hits)
        except Exception as e:
            log(f"✗ 抓取频道失败 {ch_url}：{e}")

    if not matched:
        log("今日所监测频道暂无未处理的新更新，任务正常结束。")
        return 0

    if not args.no_yt_filter and any(ep.get("source") == "youtube" for ep in matched):
        matched = filter_youtube_episodes(matched)
        if not matched:
            log("今日 YouTube 更新经 AI 预筛后无符合硅谷大佬/AI 科技标准的视频，任务正常结束。")
            return 0

    log(f"\n共发现 {len(matched)} 集待处理：")
    for idx, ep in enumerate(matched, 1):
        log(f"  {idx}. 《{ep['podcast']}》{ep['title']} ({ep['pub_date_str']}, {format_duration(ep['duration'])})")

    if args.dry_run:
        log("（--dry-run 模式，到此结束）")
        return 0

    ok_count = 0
    fail_count = 0
    for idx, ep in enumerate(matched, 1):
        log(f"\n--- [{idx}/{len(matched)}] ---")
        try:
            record = process_episode(
                ep=ep,
                state=state,
                model_size=args.model,
                language=args.language,
                keep_audio=args.keep_audio,
                upload_feishu=not args.no_feishu,
                send_dm=args.send_dm,
                proxy=args.proxy,
            )
            processed_map[ep["eid"]] = record
            save_state(state)
            ok_count += 1
        except Exception as e:
            fail_count += 1
            log(f"✗ 处理失败：《{ep['podcast']}》{ep['title']} -> {e}")
            log(traceback.format_exc())

    log("\n" + "=" * 60)
    log(f"任务结束：成功 {ok_count} 集，失败 {fail_count} 集 | 本地归档根目录：{WORK_DIR_ROOT}")
    log("=" * 60)
    return 0 if fail_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
