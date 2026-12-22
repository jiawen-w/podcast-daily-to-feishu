# Podcast Daily to Feishu

自动追踪你关注的小宇宙播客频道与 YouTube 科技 / AI 访谈频道，每天定时抓取当天更新，在 Apple Silicon 上通过 MLX Whisper 本地转写，用大模型整理成重点清晰、无大段文字墙的中文结构化笔记，再由 AI 按内容主题自动归档到飞书云盘对应的 6 大话题文件夹，并通过飞书私信推送摘要与文档链接。

## 核心特性

- **双平台统一监控**：一份 `channels.txt` 同时支持小宇宙频道与 YouTube 频道（`@handle` / `/channel/UC...`）。
- **YouTube AI 选题预筛**：自动过滤 `#shorts` 短视频；下载音频前先由 AI 批量筛选标题与简介，只保留硅谷大佬访谈与头部 AI / 科技深度内容，跳过娱乐八卦与无关视频（可用 `--no-yt-filter` 关闭）。
- **Apple Silicon GPU 加速转写**：基于 `mlx-whisper` 本地转写，中文自动 `opencc` 繁转简，英文视频自动识别原语言并输出中文笔记。
- **飞书阅读友好排版**：内置结构化整理提示词——30 秒速览、按议题拆解、干货汇总表、反共识观点与行动启发，拒绝大段文字墙。
- **按话题自动分类归档 + 私信直达**：自动由 AI 将每期节目归入 6 大固定话题文件夹（`大模型与AI前沿` / `AI应用与Agent` / `芯片算力与硬科技` / `科技巨头与商业战略` / `创业投资与人物访谈` / `人文社科与跨界视野`），文档标题自动标注 `[日期] 【频道名】标题`，并默认发一条飞书私信推送要点与链接（可用 `--no-dm` 关闭私信）。
- **断点去重**：自动记录已处理单集（`processed_episodes.json`），重复运行不重复转写、不重复建文档。

## 工作流

```
channels.txt（小宇宙 + YouTube 频道）
   │
   ├─► 抓取当天更新（小宇宙 __NEXT_DATA__ / YouTube 官方 RSS）
   ├─► YouTube AI 选题预筛（跳过 Shorts 与非科技/AI 内容）
   ├─► 下载音频（直链 / yt-dlp 多客户端容错）
   ├─► MLX Whisper 本地 GPU 转写（.txt + .srt）
   ├─► LLM 重构为结构化中文笔记（OpenAI / Anthropic 兼容接口）
   └─► AI 按 6 大话题分类 → 写入飞书云盘对应话题文件夹 + 飞书私信推送链接（可用 `--no-dm` 关闭）
```

## 快速开始

### 1. 环境依赖（macOS Apple Silicon）

```bash
brew install ffmpeg
npm install -g @larksuite/cli

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 初始化飞书 CLI（个人飞书可用）

```bash
lark-cli config init --new
lark-cli auth login --recommend
```

### 3. 配置环境变量与频道列表

```bash
cp .env.example .env
cp channels.example.txt channels.txt
```

编辑 `.env` 填入你的大模型 API Key（支持阿里云百炼、DeepSeek、OpenAI、Anthropic 等兼容接口），编辑 `channels.txt` 增删想监控的频道。

### 4. 运行与测试

```bash
# 仅预览当天命中的更新（不下载、不转写、不推送）
python podcast_daily_to_feishu.py --dry-run

# 正常运行（检查今天更新并推送飞书）
python podcast_daily_to_feishu.py

# 回溯最近 3 天
python podcast_daily_to_feishu.py --days 3

# 指定代理抓取 YouTube
python podcast_daily_to_feishu.py --proxy http://127.0.0.1:7890
```

## 定时运行（每晚 23:00）

可配合 macOS `launchd`、`cron` 或 Antigravity Automations 定时运行；建议在命令前加上 `/usr/bin/caffeinate -i` 防止长播客转写中途系统休眠：

```bash
0 23 * * * /usr/bin/caffeinate -i /path/to/.venv/bin/python /path/to/podcast_daily_to_feishu.py
```

## License

MIT
