# 课程模式结构与验证

## 模块

- app.py 管理主窗口、源选择、历史记录和主线程消息队列。课程工作在后台执行，界面回调在主线程更新。
- ui/course_window.py 承载课程证据预览、检索、选图和成果阅读，使用 ui/theme.py 与共享控件。
- core/course/ 处理视频来源标识、SRT 导入、带时间戳的课程证据、Codex 调用与输出。精确取帧供常规预览、视频包和课程模式复用。
- core/summarizer.py 保留现有摘要和问答入口，也负责通用中文分块。

## 时间线、检索和输出

本地时间线用秒表示播放时间。截图时间是实际帧的 PTS 在播放时钟上的位置，展示区间用于找同一时段的字幕。媒体和字幕的变化会影响缓存验证。源定位、字幕及生成结果保存在 output/courses 对应的课程目录。

一条证据包含课程、起止时间、原文及可选的画面 ID。搜索优先匹配原词，再按中文双字词和拉丁词评分，返回带时间范围的少量结果。弱图文关联保留原时间位置以供人工复核。恢复本地缓存时，应用校验媒体身份和引用的文件。

生成时按有序字幕与选图组织输入，提取带有起止时间和证据引用的讲述单元。超预算时分段提取并按课程顺序汇总，画面随所属分段提交。详细笔记和摘要导图分别使用同一批单元。程序校验证据编号后输出时间戳、相对图片和 UTF-8 CSV。CLI 报告的实际 Token 用量与图片计数用于比较输入方案。

新版结果保留讲述单元、体裁 Skill 快照、导图类型与状态和视觉版式。更新导图时复用单元，证据及截图选择可以复用时也用相同单元更新体裁。重新排版由本机重绘。历史结果仍用原快照读取和排版，旧版的 map_layout 字段用于兼容原导图。

## 参考实现

| 项目 | 在本项目采用的设计 |
| --- | --- |
| video-to-skill | 逐视频校准场景阈值、相似帧去重、覆盖补帧、OCR 时间线。 [固定提交与 MIT 许可](https://github.com/Paldom/video-to-skill/tree/576f5ea880f965091be26320065dd732ea483e50) |
| Video2Knowledge | 时间对齐、弱匹配提示和带来源的复习卡字段。 [固定提交与 MIT 许可](https://github.com/CacinieP/video2knowledge/tree/8db1cf83ca72e07bdb4eaf1dd567004ede649590) |
| VideoSummarizer | 时间切块及按题检索，返回少量原文证据。 [固定提交的许可声明](https://github.com/yukkidev/VideoSummarizer/blob/0c1ef5d56921f1af1873dd48fb52f7fee106e21f/pyproject.toml) |
| vts | 单条命中携带来源、时间范围和原文。 [MIT 标签的接口](https://github.com/gorynychzmey/vts/blob/build-1.11.0/vts/mcp/tools_registry/search.py) |
| offline-video-understanding | 区分时间窗口与镜头区间，按区间查看画面。 [参考分段实现](https://github.com/cgroll/offline-video-understanding/blob/16cca14fdf94970af7b26387fe66834a7306ad9e/src/ovu/segments.py) |
| OpenBrief | 点击时间戳同步定位。 [参考交互和 AGPL 许可](https://github.com/tantara/openbrief/tree/59dda6e7c585f4a2ff067e92043223c05ab01a9e) |

上述设计按本项目的 Python 和 CustomTkinter 接口实现。首版导出 CSV；后续可用同一证据和卡片结构接入课程问答、Anki 包和跨课程 MCP。

## 现有桌面工作流

普通转录支持本地文件和 yt-dlp 识别的 URL，可在字幕搜索中定位片段并通过历史重开。输出语言选英语时可使用 Whisper 翻译任务，其他语言通过所选代理 CLI 翻译并匹配原有字幕条目。

**视频包** 创建逐词字幕、按段文本、静音切点和缩略图网格。可从项目根目录使用以下命令读取精确帧，或用 FFmpeg 按保留区间渲染剪辑。现有视频包约定见 [视频包说明](../skills/video-package/SKILL.md)。

~~~bash
python -m core.video_index frame <package> 123.4
python -m core.video_render <package> edits.json out.mp4
~~~

macOS 可以通过 make_app.sh 构建本机桌面启动器。Windows 可直接用项目 .venv 的解释器启动 app.py。

## 验证

~~~powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
~~~

用长 GOP 与变帧率素材核验小数秒定位，包含短暂换页及只改数字的画面。对同一支课程检查字幕复用、代表帧、搜索结果、引用回跳和 CSV 导出。比较 Token 时固定模型、素材和产出目标，单独记输入、缓存输入和输出。正片口播样本用于验证复用和导出，中文 PPT 样本用于衡量漏帧、数字识别和图文对齐。

### 三项生成设置验证

复用《零基础小白4个月通过二建考试经验浅谈》前 5 分钟的 MP4、23 条字幕和已有截图缓存。标准笔记生成了 5 个讲述单元、5 张复习卡和一张时间线，导图节点可回查保存的证据。用相同单元生成鱼骨图只调用一次 Codex，三份 Markdown 与 CSV 的文件内容保持一致。切换到课堂讲义也只调用一次 Codex，沿用原讲述单元和时间线，正文按讲义体裁重新组织。切换到打印友好版式只在本机重新渲染。

### 早期证据流程试跑

- 在《零基础小白4个月通过二建考试经验浅谈》的 31 分 42 秒 MP4 上复用 927 条 SRT，索引包含 99 张候选。成绩表候选的实际帧时间为 00:11.767。用同一帧的成绩表裁图生成三份 Markdown 和 7 张复习卡，三科成绩均与截图一致。7 张卡片及标签已通过 Anki 的临时集合导入验证。
- 中文 PPT 测试片保留了持续 0.5 秒的换页，也保留了同页从 25 改为 35 的数字变化。RapidOCR 分别识别了两个数字。窗口测试覆盖原主题、历史侧栏展开、125% 控件缩放、搜索、字幕和结果回跳。

| 同一素材与 GPT-6-Sol | 附图 | 输入 Token | 输出 Token |
| --- | ---: | ---: | ---: |
| 先前独立试跑 | 1 | 31,362 | 5,916 |
| 项目课程模式 | 1 | 28,770 | 3,532 |

该对比反映这支课程的两套生成流程。两次使用的提示词与输出结构不同，输入降幅约 8.3%。
