---
name: live-song-split-and-upload
description: 把 VSinger 歌回、演唱会等直播回放按曲目切成独立文件并做 ffprobe 校验。默认只切片；可选 B 站多 P 投稿，必须先预览并得到用户明确确认。
allowed-tools: Read,Write,Bash,Edit,Grep,Glob
---

# 直播回放按歌切分 + 多P投稿（通用版）

> 目标：给一场回放，按曲目输出独立 MP4，尽量保留自然收尾、避开歌间闲聊。默认流程是**定终点 → 切片 → 校验 → 给用户看成品**；不需要先让用户逐首批准终点，除非用户要求。没有时间轴时，先请用户确认候选起点。
>
> 核心原则：**起点用确认过的时间轴，终点听实际音频**。用 0.25 秒声学轨迹定位，ASR 辅助判断内容，拿不准就试听或请用户确认；线上曲长只用来开搜索窗口。
>
> 投稿是可选步骤。先展示成品、校验结果和 dry-run 预览，只有收到用户对这次投稿的明确同意才加 `--run`。如果只是切歌，到本地成品为止。

---

## 0. 环境依赖

```bash
python 3.10+
ffmpeg / ffprobe          # 必须在 PATH
pip install numpy soundfile faster-whisper requests
yt-dlp                    # 下载
biliup                    # 上传（Rust CLI，见 §12）
```

### 0.1 ASR 模型（large-v2 默认，large-v3 按需）

这个流程用 **faster-whisper**（Whisper 的 CTranslate2 实现）辅助判断内容。平时用 `large-v2`；只有遇到难辨或疑似幻觉的窗口，才考虑用 `large-v3` 复核：

| 模型 | 体积（CTranslate2） | 用途 | 怎么拿 |
|---|---|---|---|
| **large-v2** | ≈ 2.9 GB（float16）/ ≈ 1.6 GB（int8 量化） | **默认**：所有尾部窗口的语境判读（最后一句歌词/「〜でした」/致辞） | `WhisperModel("large-v2")` 自动从 HF 拉，或预先下到本地目录后 `--model <dir>` |
| **large-v3** | ≈ 3.1 GB | **备用/加测**：v2 在该窗口全是幻觉、或歌词混英文/歌声密集时，换 v3 再跑一遍交叉验证 | 同上，`WhisperModel("large-v3")` |

```bash
# 预先下好（推荐，避免每次联网）
python -c "from faster_whisper import WhisperModel; WhisperModel('large-v2', download_root='models')"
python -c "from faster_whisper import WhisperModel; WhisperModel('large-v3', download_root='models')"
```

- CPU：`--compute-type int8 --threads 8`（一个 40 s 窗口约 20~60 s）。
- GPU：`--compute-type float16`，快很多；显存紧张时用 `int8_float16`。
- 两个模型都只辅助判断内容，**不要直接用 ASR 的时间戳当切点**（见 §5）；用 §6 的声学轨迹定位，必要时试听。

本 skill 目录：

```
live-song-split-and-upload/
├── SKILL.md                     ← 本文档
├── scripts/
│   ├── extract_features.py      # 解码 16k 音频 + 0.5s 特征 + 粗区域表
│   ├── timeline_to_csv.py       # 起点清单(timeline.txt) → result CSV 骨架
│   ├── detect_segments.py       # 【没时间轴时】自动提出候选段
│   ├── tail_trace.py            # 0.25s 游程轨迹（定终点的唯一证据）
│   ├── transcribe_tail.py       # 尾部 ASR（只判内容，不判时间）
│   ├── split_by_csv.py          # 按 CSV 重编码切分
│   ├── verify_parts.py          # ffprobe 校验（可作上传门禁）
│   └── upload_multipart.py      # 带门禁的 biliup 多P上传器
└── example/
    ├── timeline.example.txt     # 时间轴写法
    ├── windows.example.txt      # tail_trace 的窗口文件写法
    └── result.example.csv       # CSV 字段样例
```

### 目录约定（强烈建议）

```
工作根目录/
├── tmp/<tag>/            # 单个视频的所有临时文件，切完/传完整个删掉
│   ├── work/             # audio16k.wav / features.npz / win_*.txt / verify_*.json
│   └── *.py              # 该视频的一次性脚本（由上一个视频的脚本复制改参数生成）
├── output/<ID>_v1/       # 切片成品（保留）
├── result_<ID>.csv       # 切片计划（保留）
└── evidence/<ID>/        # verify/轨迹/ASR/上传日志（保留，几百 KB）
```

好处：临时文件有明确归属，清理时 `rm -rf tmp/<tag>` 一把就行，不会误删成品或别的软件。

---

## 1. 下载（yt-dlp）

```bash
# 完整回放（推荐：先取最省事的可用格式，再让 yt-dlp 合并）
yt-dlp -f "bv*+ba/b" --merge-output-format mp4 \
  -o "%(upload_date)s_%(id)s_%(title).80s.%(ext)s" \
  "https://www.youtube.com/watch?v=<ID>"

# 只想要 1080p 以内、体积可控
yt-dlp -f "bv*[height<=1080]+ba/b[height<=1080]" --merge-output-format mp4 -o "<ID>.%(ext)s" "<URL>"

# 直播中/刚开始的回放：等 YouTube 处理完再下（有 live_status 检查）
yt-dlp --no-part -f "bv*+ba/b" "<URL>"
```

要点：

- **用 `--no-part` 或接受 `.part` 临时文件**：`yt-dlp` 会先写 `.part`，别在下载未完成时就开始切片。
- 下载后先 `ffprobe` 看双流时长是否一致（视频/音频差 > 1 s 说明合并或下载有问题）。
- 需要 cookie（会员限定/年龄限制）时：`--cookies cookies.txt`（Netscape 格式）。**不要把 cookies 文件放进共享包**。
- 下载只是第一步：**看到文件出现 ≠ 下载完成**，用 `yt-dlp` 的退出码或 `ffprobe` 时长判断。

---

## 1.5 两种输入：有时间轴 / 没时间轴

这个 skill 的入口就是“一场视频 + 一份起点信息”。两种入口都支持：

### A. 有时间轴（最常见）

把起点清单写成普通文本文件，**放在视频旁边、叫 `timeline.txt`**（这只是一种便于交流的约定，文件放哪儿都行，脚本不依赖路径）。然后把视频和这个文件一起交给会读 skill 的 AI：

```
proj/2026-12-08_ID/
├── video.mp4          # 回放
├── timeline.txt       # 你写的起点清单（AI 读这个）
└── …                  # 之后的 work/ output/ 由 AI 生成
```

```
# timeline.txt 示例（行格式很宽松，混写也行）
1. 03:05 I believe what you said / 亜咲花
2   12:31 Analogy / 彩音
- 26:12 回レ！雪月花 - 原田ひとみ／茅野愛衣／小倉唯
1:11:14  重大告知~~          # 没有序号的行默认不收，加 --extra 才作为附魔P
```

对应一句话：“**用 live-song-split-and-upload 这个 skill，按 timeline.txt 把 video.mp4 切了**”。

AI 内部会走：`timeline_to_csv.py --timeline timeline.txt --out result_<ID>.csv` → 得到只带起点的 CSV → 再按 §4~§10 补终点、切分、校验。

### B. 没时间轴（自己找段）

一句话：“**没有时间轴，你自己找出这首歌/这场的段落，先给我候选清单我确认**”。AI 走：

```bash
python scripts/extract_features.py --input video.mp4 --workdir tmp/<tag>/work
python scripts/detect_segments.py --workdir tmp/<tag>/work     # 输出候选 + timeline.proposed.txt
```

候选是**粗筛**（只用电平，不分音乐/人声），典型偏差：

- 安静钢琴尾奏 / 轻声段落会被拆成两块 → 先跑 `tail_trace.py` 看两边是否都是纯器乐，是就合回同一首；
- 开场 BGM、结尾固定片尾曲、长时间朗读也会被列为候选 → 靠 `transcribe_tail.py` 或人工听删掉；
- 歌名未知 → 拿每个候选尾部的 ASR 找「〜でした」，或直接向用户确认。

确认后的清单就写回 `timeline.txt`，后面与 A 完全相同。

### C. 给 AI 的提示模板（可直接叉页）

```
用 live-song-split-and-upload 这个 skill 处理这个回放：
  视频：<绝对路径>/video.mp4
  起点清单：<绝对路径>/timeline.txt      ← 没有这一行就等于“你自己找段”
要求：
  1) 每首歌的终点用 0.25s 声学轨迹定，并留 0.75~1.0s 后置空白（SKILL.md §6-§7）
  2) 给每首写一句中文终点依据，定好后再切分
  3) 切完跑 verify_parts.py，把成品和校验结果给我
  4) 只在我要求投稿时做 dry-run；等我明确同意后才正式上传
```

> 关键约定：**AI 不应该自己发明起点**。有时间轴就逐字用；没时间轴的候选必须给人/ASR 确认后才能当成起点。

---

## 2. 时间轴（起点清单）

自己（或让主播/观众）记下每首歌的起点，写成纯文本：

```
1. 11:36 そばかす / JUDY AND MARY
2. 18:18 絆ノ奇跡 / MAN WITH A MISSION × milet
3. 26:12 回レ！雪月花 / 原田ひとみ／茅野愛衣／小倉唯
```

- **这个文件放在哪里都行，脚本不读它**（没有“必须在下载文件夹”“必须叫 时间轴.txt”这种约定）。它只是给人看的草稿；真正被 `split_by_csv.py` 读入的机器输入是你手写的 `result_<ID>.csv`（§8）。想让 AI 一步把起点清单变成 CSV，用 `scripts/timeline_to_csv.py --timeline timeline.txt --out result_<ID>.csv`。
- 起点**逐字照抄**，不要自己“感觉差不多就往前挪两秒”。
- 未编号的条目：只有确实是**一段真实演唱/表演**时才作为附属 P 切出来；若只是闲聊、念稿、失败重来，就不切，在报告里备注一句。
- 时间轴里的曲名/歌手可能有错字或"报了两个其实只唱了一个"：用 §5 的 ASR 反查确认，**以音频为准**。

---

## 3. 特征提取（定位用）

```bash
python scripts/extract_features.py --input "<回放>.mp4" --workdir tmp/<tag>/work
```

产出：

| 文件 | 说明 |
|---|---|
| `probe.json` | ffprobe 原始信息 |
| `audio16k.wav` | 单声道 16 kHz，后续所有步骤只读它 |
| `features.npz` | `db` / `flatness` / `centroid`（默认 0.5 s hop） |
| `map_summary.txt` | 粗略 `>-45 dB` 区间表 |

**`map_summary.txt` 只能用来找"歌体大概在哪"，绝对不能用来定终点。** 它会把"主歌体"和"主播说话"混在一起，也会把一首歌因中途能量下陷拆成两段（同一首歌出现两个相邻区间时，先用 ASR 确认是不是同一首）。

音频固定转 **16 kHz 单声道 `audio16k.wav`**：后面的 `tail_trace.py` / `transcribe_tail.py` 都按 16 kHz 读它（`--sr` 只作为例外保留，不建议改）。

---

## 4. 线上时长（只用来开窗）

查每首歌的**完整版**时长（iTunes / MusicBrainz / netease / qqmusic 都行），算：

```
expected_end = start + official_duration
```

- 过滤 `TV size / Game size / Live / Remix / cover / instrumental / off vocal / sped up / slowed`。
- 用途**只有一个**：决定 §5、§6 的搜索窗口位置。
- 官方时长与实唱差 −6 ~ +8 s 属于正常（live 会加长尾奏、省略段落）。**差得多的，一律以音频为准**，不要按官方截断。
- 常见坑：线上匹配到 `MRM REMIX`、`Yui final ver.`、`Album Ver.` 等版本，时长差几十秒，别被骗。

---

## 5. 尾部 ASR（判"内容"，不判"时间"）

```bash
python scripts/transcribe_tail.py --workdir tmp/<tag>/work --out win_a.txt \
  --model large-v2 --language ja \
  --window 420-470 --window 1005-1055 --window 1479-1521
```

窗口取「expected_end − 25 s ~ expected_end + 20 s」，每批 5~8 个窗口。固定参数（脚本已内置）：

```python
vad_filter=False, condition_on_previous_text=False,
beam_size=1, log_prob_threshold=-1.0,
no_speech_threshold=0.9, compression_ratio_threshold=None
```

能用的锚点（只用来确认"这是歌尾 / 这是 MC"）：

- 最后一句**真歌词**
- 主播念曲名「〜でした」
- 报下一首 / 感谢 / 结束致辞（「またね」类）

**必须当幻觉丢弃**（尾部 ASR 在安静段会疯狂重复）：

| 幻觉样式 | 例子 |
|---|---|
| 固定客套话 | `ご視聴ありがとうございました`、`I'm so sorry for the inconvenience` |
| 单词循环 | 每 3 秒一个 `me`、`We are`、`I'm a little bastard` |
| 标题/章节标签 | `第32話 名古屋の結晶`、`次回予告`、`【ED】`、`作詞・作曲・編曲 初音ミク` |
| 无限拉长音 | `あああああ…`、`んんん…`、`ほんっっっっ…` |
| 超长乱码/别的语言 | 与曲目无关的整段英文/中文 |

**ASR 的时间戳不可信**：可能提前（把"谢谢"标在音乐还没停的时候），也可能滞后 10 秒以上。所以时间只交给 §6。

---

## 6. 0.25 s 声学轨迹（辅助定位终点）

这些数值是线索，不是音乐/语音分类器。短开口可能不会出现在游程摘要里；尾奏、说话或 BGM 难分时，试听候选切点前后音频。

```bash
python scripts/tail_trace.py --workdir tmp/<tag>/work \
  --window "01 song:420-470" --window "02 song:1005-1055"
# 或把窗口写进 windows.txt，一次跑完
python scripts/tail_trace.py --workdir tmp/<tag>/work --windows windows.txt
```

输出形如：

```
15:30.00 - 15:49.50  LOUD  19.5s  mean  -20.4  min  -29.4  | flat 0.034 cent  2269
15:50.00 - 15:50.50  FLR    0.5s  mean  -68.5  min  -73.0  | flat 0.016 cent  2409
15:50.50 - 15:50.75  SIL    0.2s  mean  -83.6  min  -83.6  | flat 0.115 cent  2572
15:51.00 - 15:53.50  LOW    2.5s  mean  -49.3  min  -52.7  | flat 0.001 cent   822
15:55.50 - 15:56.00  MID    0.5s  mean  -35.4  min  -35.8  | flat 0.090 cent  2313   ← 她开口了
```

读三件事：

1. **音乐还在**：`-13 ~ -25 dB`，有自然起伏，`flatness` 低但 `centroid` 常在 1~2.5 kHz。
2. **开始淡出 / 掉进噪底**：持续 `-40 ~ -55 dB` 的平段 = 混响尾音/收尾和弦；掉到 `-60 ~ -80 dB` = 快没了；`-90 ~ -95 dB` 或恰好 `-200 dB` = **数字静音**。
3. **谁先出现**：主播说话 `-20 ~ -35 dB` 但波形不规则，`flatness` 约 `0.02~0.15`，`centroid` 常 >1.5 kHz。

> 不同源的噪底不同：AV1/Opus 常见 `-93 ~ -95 dB`；H.264/AAC 常见 `-44 ~ -52 dB` 平段。
> **`-41 ~ -48 dB` 的短平段属于"尾音"，不是静音，也不算"歌曲内容"。**

### 反例：不要用"电平一低就切"

- **曲中静音不是结尾**：深谷后歌词恢复，就继续往后找（可用 `--smooth` 看趋势）。
- **响度低≠不是音乐**：安静的钢琴尾奏可以整段 `-35 dB / flatness 0.000 / centroid 600 Hz` 持续 1 分钟——那仍然是曲子，切早了会砍掉整段尾奏。
- **响度回升≠不是音乐**：尾句可能再冲一次 `-18 dB`，但 `flatness ≈ 0.001`、`centroid 800~1300 Hz`，仍属音乐。
- **固定片尾 BGM**：很多频道最后会放一首固定的 outro（`-21 dB` 左右、`flatness 0.001~0.02`、`centroid 300~1200 Hz`，有时有歌词），必须以"致辞结束后、BGM 起播前"为终点。

---

## 7. 定尾点规则（核心）

1. 终点 = **音乐织体真正结束的那一点**（掉进噪底/数字静音的第一帧之后，或尾奏彻底收干净之后）。
2. **后置空白（post-roll gap）：再往后多留 0.75~1.0 s。**
   - 目的：分 P 连播时听起来是"歌已经结束了"，而不是精准秒切、或人声一停就切断导致下一首像是接上了。
   - 硬降 / 数字静音 → 留 `0.75~1.0 s`。
   - 平滑淡出 / 有混响尾音 → **等尾奏彻底消失**再留 `0.75~1.0 s`。
   - **唯一例外**：主播开口距音乐结束不足 1 s 时，只能留 `0.25~0.5 s`（宁短不切入说话）。
3. 上限：主播实质开口前。绝不带入 MC / 感谢词 / 报下一首 / 十秒级留白。
4. 曲中静音不是结尾（见 §6 反例）。
5. **末曲特殊规则**：把结束致辞听完（「またね」类），切在固定片尾 BGM 起播前。
6. 与官方时长差在 `-6 ~ +8 s` 通常正常；超出就回头查：是不是切到了 MC（偏长）或砍掉了尾奏（偏短）。
7. 每个终点写一句中文 `boundary_reason`：**第几秒开始淡出 / 掉到多少 dB / 切在哪 / 之后谁在说话**。这句话是将来唯一能复盘的证据。

---

## 8. 生成 CSV（切片计划）

字段（列名不用一模一样，但 `scripts/verify_parts.py` 会优先读这几个）：

```
n, title, artist, start, start_sec,
audio_detected_end, audio_detected_end_sec,
audio_detected_duration, audio_detected_duration_sec,
online_duration, online_duration_sec,
online_estimated_end, online_estimated_end_sec,
deviation_from_expected_sec, audio_minus_online_sec, abs_diff_sec,
compare_status, audio_method, threshold_db, end_buffer_sec,
online_source, online_url, boundary_reason
```

建议取值：

- `compare_status = manual_context_verified_v2`（人工语境确认）
- `audio_method = faster_whisper_large_v2_asr_context_plus_adaptive_rms_tail_plus_postroll_gap`
- `end_buffer_sec = adaptive_0.75_to_1.0_postroll_gap`（例外时写实际值）
- 文件用 `utf-8-sig` 写，Excel 打开不乱码。

参考 `example/result.example.csv`。

> 用 `timeline_to_csv.py` 生成的是“只有起点”的骨架（`compare_status=start_only_pending_end`）：定完每首终点后，把 `audio_detected_end` / `audio_detected_end_sec` / `audio_detected_duration_sec` 补上，并把 `compare_status` 改成 `manual_context_verified_v2`。

---

## 9. 切分

切分前确认每一行都有已判定的 `audio_detected_end_sec`，且起止在源文件范围内。切分脚本在缺失终点时会回退到线上估算或源文件末尾，不能用这个回退代替定终点。脚本可能在有失败片段时仍正常退出，请看逐段汇总并执行下一节校验。

```bash
python scripts/split_by_csv.py \
  --input "<回放>.mp4" \
  --csv result_<ID>.csv \
  --outdir output/<ID>_v1
```

- `split_by_csv.py` 用 **libx264 `-preset veryfast -crf 18` + AAC 192k 重编码**（不是 `-c copy`）。重编码换来干净的关键帧，避免平台端“开头卡帧/上传后被跳过”。
- 输出命名 `01_歌名.mp4`、`02_歌名.mp4` …（数字前缀用于排序，uploader 会检查 `01..N`）。
- **默认拒绝往已有切片文件的目录里写**（需换 `_v2` 目录，或显式 `--force`）；ffmpeg/ffprobe 不在 PATH 时用 `--ffmpeg/--ffprobe` 指路径。
- 纯音频源（mp3/m4a/无视频流的容器）也支持：会自动改用 `-vn` 并按 `--format` 选编码（mp3→libmp3lame，wav→pcm_s16le，其他→aac）。
- 长任务请**后台启动**（`nohup` / `start /b` / `DETACHED_PROCESS`），日志写文件，用「文件数 + 最后一个文件大小稳定」判断结束，别用管道退出码。

---

## 10. 校验（上传门禁）

```bash
python scripts/verify_parts.py \
  --csv result_<ID>.csv --dir output/<ID>_v1 \
  --out tmp/<tag>/work/verify_v1.json
```

必须同时满足：

- CSV 行数 == 渲染文件数，且文件名 `01..N` 顺序对应；
- 每首实际时长与计划时长差 `< 1 s`（重编码正常误差 0~0.03 s）；
- 每行都能算出“计划时长”（`audio_detected_duration_sec`，或 `start`+`end` 两列），否则直接判 FAIL；
- 无异常短的片段（默认 <100 s 会提示 review；有些歌本来就短——如 60 秒的 TV 短版——那属于正常，不要重切）。

文件名被 sanitize 弄坏时（`? : / 〜 ・` 被吞掉或变 `?`），先按数字前缀重命名再校验。

---

## 11. 封面 / 标题 / 简介

```bash
# 标题
yt-dlp --skip-download --print title "<URL>"

# 封面（YouTube 优先 maxres，失败再降级，或直接抽帧）
yt-dlp --skip-download --get-thumbnail "<URL>"      # -> https://i.ytimg.com/vi/<ID>/maxresdefault.jpg
# 抽帧兜底（回放封面经常是自定义图，不代表画面）
ffmpeg -ss 3 -i "<回放>.mp4" -frames:v 1 -q:v 2 cover.jpg
```

- 标题：`【歌切】` + 原视频标题，把 `/` 换成 `⧸`（B 站标题里 `/` 容易被截断）。可在后面追加专题后缀，如 `【<专题名>】`。
- 简介：源链接 + 空行 + 曲目列表。两种风格：
  - `1 歌名-作者`
  - `1. 11:36 歌名 / 作者`（时间轴风格，更直观）
- 需要解释某段非歌曲内容（重大告知、嘉宾介绍、联动预告）时，用 ASR 转写后写成中文摘要追加在列表后面；**不要**把整段机翻塞进简介。
- tag 建议：按你的内容选（例如 VTuber 直播用「虚拟主播」；音乐专题可加作者/系列名）。`upload_multipart.py --tags` 不填就不传 `--tag`。

---

## 12. 上传（biliup 多P）

实际上传由第三方工具 **[biliup](https://github.com/biliup/biliup)**（Rust CLI）完成，包括登录态、分 P 上传、封面和投稿参数。本仓库不包含 biliup 本体；安装说明和许可证见上游仓库。
本包里的 `scripts/upload_multipart.py` 是个包装脚本：检查文件、顺序、封面和所提供的报告，拼好投稿元数据，再后台调用 `biliup`。只在需要投稿时进入本节；请用绝对路径指定成品目录、封面、biliup 和凭据，否则后台进程可能因工作目录不同而找不到它们。

```bash
python scripts/upload_multipart.py \
  --csv result_<ID>.csv --dir "/absolute/path/output/<ID>_v1" \
  --cover "/absolute/path/cover.jpg" \
  --title "【歌切】<原视频标题>" \
  --source "https://www.youtube.com/watch?v=<ID>" \
  --tags "<tag1>,<tag2>" --tid 31 --copyright 2 \
  --biliup /path/to/biliup --cookies /path/to/cookies.json \
  --verify tmp/<tag>/work/verify_v1.json \
  --log tmp/<tag>/work/upload_biliup.log
# 默认 dry-run。确认成品和投稿预览、且用户明确同意后，再加 --run。
```

它背后等价于下面这条 biliup 命令（想自己手敲就这么写）：

```bash
biliup -u cookies.json upload --submit app \
  --copyright 2 --tid 31 \
  --title "【歌切】<原视频标题>" \
  --desc "<源链接 + 曲目列表>" \
  --tag "<tag1>,<tag2>" \
  --cover cover.jpg \
  --source "<源链接>" \
  output/<ID>_v1/01_*.mp4 output/<ID>_v1/02_*.mp4 ...
```

- `--submit app`：走 APP 投稿接口（多P 最稳）。
- `--tid 31`：分区 id（31 = 动画-综合；其他分区自己查）。
- `--copyright 2`：2 = 转载，1 = 自制。
- 文件参数顺序 = 分 P 顺序，所以文件名要 `01_`…`NN_`。

脚本会检查文件数、前缀顺序和封面，`--verify` 本身却是可选的，报告也未与当前文件绑定。实际投稿前必须先让本批次的 `verify_parts.py` 成功退出，传入新报告；如果修改了 CSV 或成品，就重新校验。时长校验不等于内容校验。

判断成功**只看日志**：

```
N 条  Upload completed:
All files uploaded successfully, checkpoint removed
APP接口投稿成功
ResponseData { code: 0, data: { "aid": ..., "bvid": ... } }
```

### 上传常见问题

| 现象 | 处理 |
|---|---|
| `Error: after retries` / HTTP 500 | 先确认 B 站是否已生成稿件，再决定是否重试。`--retry` 只允许归档旧日志并重新启动 biliup；能否续传取决于 biliup 的检查点，不能保证不会重复投稿。 |
| 两个投稿同时跑时更容易 500 | 串行上传，别并行 |
| 想改标题/简介重投 | 删掉旧稿或直接投新的；`--retry` 只续传不重置 |
| 分P 顺序错 | 文件名必须 `01_`、`02_`…；uploader 会在乱序时拒绝 |
| 上传很慢（1 小时以上） | 节点问题，等它跑完；日志能看出进度 |

---

## 13. 完稿自检清单

- [ ] 起点与时间轴逐字一致（数量、顺序）；没时间轴时，候选段已人工/ASR 确认过
- [ ] CSV 里没有残留的 `start_only_pending_end`（说明还有未定终点的行）
- [ ] 每首都有 0.25 s 轨迹依据 + 中文 `boundary_reason`
- [ ] 每首都留了 0.75~1.0 s 后置空白（例外 ≥0.25 s），没有"音乐一停就切"
- [ ] 没有 MC / 感谢 / 报曲名 / 十秒级留白进入切片
- [ ] 末曲在致辞后、固定片尾 BGM 前结束
- [ ] ffprobe 全通过（N/N、max_abs_delta < 1、总字节数记录）
- [ ] 封面、标题、简介、tag 就位
- [ ] 证据留档（verify / 轨迹 / ASR / 上传日志），临时目录可整体删除

---

## 14. 移植到其他场景

同一套方法可以直接换用途，只改"段"的定义：

| 场景 | 起点来源 | 终点判据 |
|---|---|---|
| 歌枠 / 演唱会 | 曲目时间轴 | 音乐织体结束 + post-roll |
| 电台 / 播客分段 | 章节或话题清单 | 说话停顿 ≥1.5 s + 下一段开口前 |
| 语言课 / 讲座 | 课程大纲时间点 | 同上，但阈值放宽到 2~3 s |
| 游戏实况高光 | 弹幕/评论时间点 | 音量与频谱突变（爆炸/欢呼）后 2 s |

改的只是 §6 的读法与 §7 的 `end_buffer_sec`；**"起点人工、终点声学、写完理由、先校验再上传"** 这条主线不要变。

---

## 15. 分享注意

- `cookies.json` / `cookies.txt` 是**等同于账号密码**的凭据：不要提交到 git、不要放进压缩包、贴日志前先脱敏。
- ASR 日志、`win_*.txt` 里可能出现观众昵称、SC 留言，分享前自行检查。
- 本包里的脚本不含任何私有路径、频道名或 cookie，可直接给对方；对方只需要自己改 `--biliup`、`--cookies` 和自己平台的 tag/分区。
