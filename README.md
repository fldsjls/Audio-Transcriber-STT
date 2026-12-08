# Audio Transcriber STT

打开桌面应用 **AI 笔记**，可把音频、视频和 URL 转成可搜索、带时间戳的文字。Whisper 在本机转录。笔记、摘要、CLI 翻译和问答共用主界面选择的 AI 引擎和模型，默认使用 Codex CLI 配置。

| 工作流 | 产物 |
| --- | --- |
| 转录与摘要 | 文本、SRT、Markdown、PDF，支持历史记录和时间戳回看 |
| AI 笔记生成器 | 搜索文字或画面证据、标准笔记或课堂讲义、可选结构的 SVG 摘要导图、自测题和 Anki CSV |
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

## 转录和生成笔记

本地来源选 **音视频 → 浏览**。文件可以混选和追加。点击 **仅转录** 或 **转录并生成摘要**，程序按列表顺序处理全部文件。点击文件卡片可打开对应结果，亮起的外边框表示当前查看的文件。网络来源在 **网络连接** 选项下方填写网址并点 **加载链接**。预览下方的 **连接设置** 用于调整下载选项。重启后恢复上次使用的来源标签和设置区展开状态。

1. 在主窗口 **转录设置** 选择 Codex、Claude 或 OpenCode 及其模型，并完成所选 CLI 的认证。点击一个本地文件卡片，或加载一个网络链接，再点 **AI 笔记生成器**。网络笔记默认优先取最高 720p 的视频，也可在 **连接设置** 中选 **仅音频**。
2. 点 **准备证据**。应用先复用同源证据或原文，再检查内嵌文字字幕，最后用本机 Whisper 识别可用音轨。音频显示带时间戳的文字，视频还可检查代表帧和 OCR。
3. 视频证据载入后默认勾选全部候选帧。用同一个按钮清空选帧或重新全选，也可为单帧替换裁图。预览左侧看图，右侧看关联字幕和 OCR。
4. 选择 **思维结构、体裁风格、视觉版式**，点 **生成笔记**。生成器底部显示主界面选中的 AI。点击结果中的时间戳核对证据，或打开 HTML、SVG 与复习卡 CSV。

RapidOCR 是可选的本地识别组件。Windows 可用以下命令为当前项目安装：

~~~powershell
uv pip install --python .venv\Scripts\python.exe -r requirements-ocr.txt
~~~

转录、视频解码、选帧、OCR 和检索在本机完成。确认生成时，所选 AI 接收准备好的原文、画面文字和已勾选截图。每批最多 12 张、合计最多 12 MiB。结果记录使用的引擎、可取得的模型、CLI 提供的 Token 用量及附图张数。

## 文档

- [界面与时间戳联动](docs/ui-course-notes.md) · 文件列表、搜索、选帧和任务恢复
- [思维结构、体裁风格与视觉版式](docs/course-styles.md) · 选择导图、管理 Skill、重排版面
- [AI 笔记生成器使用指南](docs/course-notes.md) · 下载设置、文字与画面证据、笔记生成和 Anki 导入
- [项目结构、时间线与验证](docs/course-development.md) · 模块、缓存、测试和上游参考

普通转录优先读取符合识别语言的本地内嵌文字字幕，必要时识别音轨。普通网络转录和摘要使用音频。**连接设置** 中的下载选项用于准备 AI 笔记的素材。转录结果可继续导出 SRT。

本地列表和网络链接分别保留本次运行中的来源。选入本地文件后，应用在后台核对同源转录历史和笔记缓存，并在文件卡片上标记。点击卡片可打开可用的转录或摘要，回看时间戳。每个有结果的转录任务分别保存到历史，处理失败的原因显示在对应行。将鼠标停在状态点或省略的文字上，可查看全文。 [本地文件缓存](docs/ui-course-notes.md#本地文件缓存)

主窗口搜索可在当前标签页或全部四页中匹配关键词。点击 **下一处** 或按 `Enter` 可在当前页循环查看高亮结果。左侧历史记录按钮与右侧设备标识之间会暂显任务状态。 [主窗口搜索](docs/ui-course-notes.md#主窗口搜索)

点 **历史记录**，悬浮面板会覆盖左侧文件与设置区。选择一条记录即可在右侧查看已保存的结果，面板会自动收起。也可以再次点击按钮、点击面板外或按 Esc 收起。

原项目作者 [Mateo Soto](https://github.com/Mats2208)。项目采用 [MIT 许可证](LICENSE)。
