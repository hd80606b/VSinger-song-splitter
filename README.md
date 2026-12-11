# VSinger Song Splitter · VSinger 通用切歌skill+脚本

一个用于将 VSinger 的歌回 / Live 录播按单曲逐首切分为独立 MP4 文件的 Skill，支持直接向 B 站进行多 P 投稿（默认投递至音乐区，并自动打上管人 Tag）。

**前置准备（发挥全部功能所需）**

* **Whisper 本地语音模型**：建议同时下载 `large-v2` 和 `large-v3` 两个模型。流程默认使用 `large-v2` 识别片段尾部是歌词、报幕还是闲聊，拿不准时会自动调用 `large-v3` 进行复核。
* **B 站上传工具**：如需使用自动投稿功能，请另行下载并配置 `biliup`（详见文档最后一节）。

**关于本项目**

本 Skill 由个人经验总结编写。原版仅用于切某位个人势 VSinger 的歌回，上传前已改造为通用切歌版本。

> 注：分割线以下的部分均由 AI 书写。

---
## 两种用法（跟 AI 说一句话）

把你自己的视频和清单放一起，目录长这样就行：

```
2026-12-08_ID/
├── video.mp4       # 回放本体
├── timeline.txt    # 你写的起点清单（可缺省）
└── …               # 剩下的由 AI 生成
```

```
# A. 有时间轴
用 live-song-split-and-upload 这个 skill，按 timeline.txt 对 video.mp4 进行歌切，不要上传。

# B. 没时间轴
用 live-song-split-and-upload 这个 skill 直接对 video.mp4 进行歌切，自行判断起点并切一版，标出拿不准的片段供我试听，不要上传。
```

如需投稿，再让 AI 先生成 dry-run 预览；确认成品、标题、简介和分 P 顺序后，明确同意才正式上传。

时间轴推荐写成 `1. 11:36 歌名 / 作者`（见 `example/timeline.example.txt`）。`scripts/timeline_to_csv.py` 会把它转成 CSV 骨架；没有序号或列表符的条目默认跳过，只有确实要收录时才加 `--extra`。

## 命令行快速上手

```bash
# 0) 依赖
#    本地切片：Python 3.10+、ffmpeg / ffprobe
#    pip install numpy soundfile faster-whisper
#    ASR：large-v2 默认，large-v3 按需复核（见 SKILL.md §0.1）
#    仅下载时需要 yt-dlp，仅投稿时需要 biliup（Rust CLI）

# 1) 可选：下载已有授权的回放
yt-dlp -f "bv*+ba/b" --merge-output-format mp4 -o "%(id)s.%(ext)s" "<URL>"

# 2) 提取音频特征（解码 16k + 0.5s 特征）
python scripts/extract_features.py --input <ID>.mp4 --workdir tmp/<tag>/work

# 3) 起点清单 → CSV 骨架（没有时间轴就跳过这步，用 detect_segments.py，见下）
python scripts/timeline_to_csv.py --timeline timeline.txt --out result_<ID>.csv
python scripts/detect_segments.py --workdir tmp/<tag>/work      # 备选：没时间轴时先提候选

# 4) 查官方时长算 expected_end，然后跑尾部 ASR + 0.25s 轨迹
python scripts/transcribe_tail.py --workdir tmp/<tag>/work --out win_a.txt \
    --model large-v2 --window 420-470
python scripts/tail_trace.py --workdir tmp/<tag>/work --windows example/windows.example.txt

# 5) 按轨迹定终点（见 SKILL.md §7），填到 result_<ID>.csv
#    每行至少填 audio_detected_end_sec；不要用线上估算代替已确认的终点。

# 6) 切分 + 校验
python scripts/split_by_csv.py --input <ID>.mp4 --csv result_<ID>.csv --outdir output/<ID>_v1
python scripts/verify_parts.py --csv result_<ID>.csv --dir output/<ID>_v1 --out verify_v1.json

```

## 可选：B 站投稿

先确认 `verify_parts.py` 成功退出，且报告对应当前这批文件；时长校验不能替代试听。上传脚本的 `--dir`、`--cover`、`--biliup`、`--cookies` 请用绝对路径。下面只做预览，不上传：

```bash
python scripts/upload_multipart.py --csv result_<ID>.csv --dir "/absolute/path/output/<ID>_v1" \
    --cover "/absolute/path/cover.jpg" --title "【歌切】…" --source "<URL>" \
    --biliup "/absolute/path/biliup" --cookies "/absolute/path/cookies.json" --verify verify_v1.json
```

确认成品和投稿预览、且有权发布后，再加 `--run`。如中途中断，先确认 B 站是否已经生成稿件，再决定是否重试。

## 完整说明

见 **[SKILL.md](SKILL.md)**：定尾点规则、ASR 幻觉黑名单、曲中静音/片尾 BGM 的识别、
CSV 字段、上传重试与断点续传、自检清单、移植到播客/讲座等场景。

## 注意

- **起点清单不需要放在任何特定目录**（没有 Downloads / 时间轴.txt 之类的约定）；真正被脚本读的是 `result_<ID>.csv`。
- 音频统一转 **16 kHz 单声道**（`audio16k.wav`），`transcribe_tail.py` 会据此工作；改 `--sr` 只会让下游 ASR 报错，不建议动。
- `cookies.json` / `cookies.txt` 等同账号凭据，**不要**随包分享。回放、成品、模型和运行日志也不要提交到仓库。
- 仓库以 [MIT 许可证](LICENSE) 发布自身代码；许可证不授予对回放、歌曲或封面的使用权。

## 致谢与第三方工具

感谢 [biliup 项目及其贡献者](https://github.com/biliup/biliup)提供 B 站投稿工具。本仓库不包含 biliup 本体；`scripts/upload_multipart.py` 只负责准备投稿信息并调用你单独安装的 biliup CLI。只做本地切歌不需要安装它。biliup 的安装说明和许可证请以上游仓库为准。

感谢您看到这里，如果对您有用，希望能给项目点个star，如有疑问可以私信本人B站号或者提issue
