# Audio Transcriber STT

用桌面应用把音频、视频和 URL 转成可搜索、带时间戳的文字。Whisper 在本机转录，现有摘要、翻译和问答可使用已安装的 Claude、Codex 或 OpenCode CLI。**中文课程笔记**把本地 MP4 的字幕与关键画面接入 Codex，并输出复习材料。

| 工作流 | 产物 |
| --- | --- |
| 转录与摘要 | 文本、SRT、Markdown、PDF，支持历史记录和时间戳回看 |
| 中文课程笔记 | 本地画面时间线、标准笔记或课堂讲义、可选结构的 SVG 摘要导图、自测题和 Anki CSV |
| 视频包 | 逐词时间、静音切点、预览网格，可供代理生成剪辑方案 |

## 安装与启动

首次安装使用 uv 和 Python 3.12。Windows 和 Linux 使用 faster-whisper，支持 NVIDIA CUDA 和 CPU。macOS 使用 whisper.cpp，Apple Silicon 可用 Metal。

### Windows

项目已有 `.venv` 时，在项目根目录直接启动。也可以双击 `run.bat`，启动器会优先使用项目的 Python。

~~~powershell
.\.venv\Scripts\python.exe app.py
~~~

仅当项目还没有 `.venv` 时创建环境。

~~~powershell
uv venv --python 3.12 .venv
~~~

首次安装或需要补装依赖时，使用 uv 安装到项目的 `.venv`。

~~~powershell
uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt
~~~

Windows 的 CUDA 运行库由项目依赖提供。faster-whisper 当前使用 PyAV 18 或更早的兼容版本。

### macOS 与 Linux

仅在首次安装时执行前两行。已有环境时可直接执行最后一行。macOS 使用 Homebrew Python 时，可安装对应版本的 Tk 包，例如 Python 3.12 对应 python-tk@3.12。

~~~bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python app.py
~~~

转录模型首次使用时下载到项目的 models 目录，可在后续运行复用。本地转录、抽帧和 OCR 通过 Python 依赖运行。视频包的剪辑渲染需要系统 FFmpeg。

## 生成第一份中文课程笔记

1. 安装 Codex CLI 并登录。在应用左侧选 **视频**，打开本地 MP4，再点 **中文课程笔记**。
2. 导入已有 SRT 或复用同源字幕。点 **准备证据** 后检查代表帧、字幕和 OCR。
3. 搜索课堂关键词，选中需要 Codex 看的画面。生成前可以取消选中，也可以换成同一时刻的裁图。
4. 选择 **思维结构、体裁风格、视觉版式**，点 **生成笔记**。笔记沿原课顺序整理讲述单元，导图从同一批带时间戳的单元概括全课。
5. 点击笔记里的时间戳核对字幕与画面，或打开 HTML 笔记、SVG 导图，导出复习卡 CSV。

RapidOCR 是可选的本地识别组件。Windows 可用以下命令为当前项目安装：

~~~powershell
uv pip install --python .venv\Scripts\python.exe -r requirements-ocr.txt
~~~

字幕生成、视频解码、选帧、OCR 和本地检索在本机完成。确认生成时，Codex 接收课程字幕、相关画面文字与已选截图。界面显示实际附图数，结果记录 CLI 提供的 Token 用量。

## 文档

- [课程界面与时间戳联动](docs/ui-course-notes.md) · 入口、控件、状态和验收
- [思维结构、体裁风格与视觉版式](docs/course-styles.md) · 选择导图、管理 Skill、重排版面
- [课程笔记使用指南](docs/course-notes.md) · 字幕、OCR、生成和 Anki 导入
- [项目结构、时间线与验证](docs/course-development.md) · 模块、缓存、测试和上游参考

主窗口使用简体中文。选择 **音频**、**视频** 或 **网络链接** 后，点击 **仅转录** 或 **转录并生成摘要**。在 **转录** 页签点击时间戳回看，在 **摘要** 阅读结果，在 **问答** 对转录内容提问。历史和输出保存在本机。

原项目作者 [Mateo Soto](https://github.com/Mats2208)。项目采用 [MIT 许可证](LICENSE)。
