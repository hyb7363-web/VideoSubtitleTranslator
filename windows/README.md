# 实时视频字幕翻译(英/日 → 中) · Windows 版

> 仿 Android 版 `VideoSubtitleTranslator` 实现的桌面版本,功能一一对应。

抓取 Windows 上**任意播放器**正在发出的声音(WASAPI 回环),经过语音识别 + 翻译,
以**置顶悬浮字幕**的形式实时显示中文。

- 适用于浏览器、PotPlayer、VLC、B 站客户端等一切能出声的播放器
- 支持 **英语 → 中文**、**日语 → 中文**(中文可做原声字幕)
- 两种识别方式:
  - **离线识别**(默认):Vosk 本地模型,免费、不联网,模型与 Android 版完全通用
  - **在线识别**:OpenAI 兼容的语音转写接口(默认 Groq Whisper-large-v3,有免费额度)
- 翻译可选:在线 Google 公开接口(免费无密钥)/ OpenAI 兼容接口 / 离线 Argos / 不翻译
- **字幕库**:自动写入本机 SQLite,支持搜索、会话筛选、收藏、编辑译文、复制、删除、分页
- **导出**:TXT、SRT、VTT、JSON;SRT/VTT 支持时间偏移校准,可按会话导出
- **悬浮字幕**:可拖动、字号调节、双语/仅译文/仅原文、影院大字模式、气泡最小化、鼠标穿透
- **个人设置**:灵敏度、分段时长、定时停止、阻止休眠、字号、不透明度、导出偏移、音频设备选择

## 与 Android 版的对应关系

| Android 版 | Windows 版 |
|---|---|
| `MediaProjection` + `AudioPlaybackCapture` | **WASAPI 回环**(`PyAudioWPatch`) |
| `AsrEngine.kt`(Vosk Android) | `vst/asr.py::VoskEngine`(Vosk Python,**同一套模型**) |
| `OnlineTranscriber.kt` | `vst/asr.py::OnlineTranscriber` |
| `SubtitleTranslator.kt`(ML Kit 离线) | `vst/translate.py::ArgosTranslator`(可选)/ Google 在线 |
| `OnlineTranslator.kt` | `vst/translate.py::GoogleTranslator` |
| `OverlayHelper.kt`(系统悬浮窗) | `vst/overlay.py`(置顶无边框 Tk 窗口 + 鼠标穿透) |
| `CaptureService.kt`(前台服务) | `vst/pipeline.py`(线程流水线 + 事件总线) |
| `MainActivity.kt` + `SettingsDialog.kt` | `vst/ui.py`(单窗口 + 标签页) |
| `HistoryRepository.kt` | `vst/history.py`(sqlite3) |
| `ModelManager.kt` | `vst/modelman.py` |
| `SubtitleExporter.kt` | `vst/exporter.py` |

流水线结构、能量门限、自适应噪声底、静音重置、在线切段 / 预滚缓冲、
暂停 epoch 失效、丢旧保新等策略均与 Android 版保持一致。

## 环境要求

| 项目 | 要求 |
|------|------|
| 系统 | Windows 10 / 11(x64) |
| Python | 3.10 及以上(需包含 tkinter,官方安装包默认自带) |
| 网络 | 离线识别仅首次下载模型需要;在线识别/在线翻译使用时需要 |

## 快速开始

**方式一:一键脚本(推荐)**

双击 `run.bat`。首次运行会自动创建 `.venv`、安装依赖,之后直接启动界面。

> 脚本会依次尝试 `py -3` → `python` → `python3` 来定位 Python,
> 并检查该 Python 是否带 tkinter。任何一步失败都会给出中文以外的英文提示
> (`[error] ...`)并停下,按提示处理即可。

**方式二:手动**

```bat
cd windows
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pythonw main.pyw
```

想看运行日志就用 `.venv\Scripts\python main.pyw`(带控制台);
程序崩溃时会把堆栈写到 `%APPDATA%\VideoSubtitleTranslatorWin\crash.log`。

### 启动脚本报错怎么办

| 提示 | 原因与处理 |
|---|---|
| `[error] No usable Python found` | 没装 Python,或安装时没勾「Add python.exe to PATH」。从 python.org 重装并勾上该选项 |
| `[error] Failed to create the virtual environment` | 磁盘空间不足、目录无写权限,或杀毒软件拦截。在终端手动跑一次 `python -m venv .venv` 看真实报错 |
| `[error] This Python has no tkinter module` | 用的是精简版/嵌入式 Python。从 python.org 重装,保留 `tcl/tk` 组件 |
| `[error] Dependency installation failed` | 网络问题(国内可换 pip 镜像)或代理拦截 |
| `'xxx' 不是内部或外部命令` | `run.bat` 被文本编辑器改坏(换行符变成 LF 或存成 UTF-8)。重新从仓库复制一份,或确保文件是 **ANSI/ASCII + CRLF** 换行 |

pip 换国内镜像(可选):

```bat
.venv\Scripts\pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 三步用起来

1. **准备识别模型**
   离线模式点「下载英语/日语模型」;或者把 Vosk 小型模型 ZIP 放到工程根目录的 `models/` 下
   (`vosk-model-small-en-us-0.15.zip`、`vosk-model-small-ja-0.22.zip`,来源
   <https://alphacephei.com/vosk/models>),再点「用项目自带模型」直接导入。
   (首次导入约 40MB,几秒钟完成)

2. **开始**
   点「开始实时翻译」,状态栏会显示正在监听哪个输出设备。

3. **播放**
   切到浏览器 / 播放器播放视频,字幕会浮在画面下方。
   拖动卡片可换位置,位置会自动记住。

## 目录结构

```
windows/
├── main.pyw                   图形界面入口(双击/无控制台)
├── run.bat                    一键安装依赖并启动
├── requirements.txt
├── tests/smoke_test.py        冒烟测试(不依赖音频设备)
└── vst/
    ├── config.py              设置与路径(%APPDATA%/VideoSubtitleTranslatorWin)
    ├── events.py              后台→界面事件总线
    ├── winutil.py             DPI、鼠标穿透、阻止休眠
    ├── audio.py               WASAPI 回环捕获 + 重采样到 16kHz
    ├── asr.py                 Vosk 离线识别 / OpenAI 兼容在线转写
    ├── translate.py           翻译调度(在线 Google / OpenAI 兼容 / 离线 Argos)
    ├── pipeline.py            捕获 → 识别 → 翻译 流水线
    ├── overlay.py             悬浮字幕(卡片 / 影院大字 / 气泡)
    ├── history.py             SQLite 字幕库
    ├── exporter.py            TXT / SRT / VTT / JSON 导出
    ├── modelman.py            Vosk 模型下载、ZIP 导入、完整性校验
    └── ui.py                  主界面
```

## 数据存放位置

| 内容 | 路径 |
|---|---|
| 设置 | `%APPDATA%\VideoSubtitleTranslatorWin\config.json` |
| 字幕库 | `%APPDATA%\VideoSubtitleTranslatorWin\subtitles.db` |
| 识别模型 | `%APPDATA%\VideoSubtitleTranslatorWin\models\` |
| 崩溃日志 | `%APPDATA%\VideoSubtitleTranslatorWin\crash.log` |

API Key 只保存在本机 `config.json` 中;在线识别会把音频上传到你填写的服务商。

## 在线识别可选服务(均为 OpenAI 兼容)

| 服务 | 接口地址 | 模型 | 说明 |
|---|---|---|---|
| Groq(默认) | `https://api.groq.com/openai/v1` | `whisper-large-v3` | console.groq.com 免费注册 |
| OpenAI 官方 | `https://api.openai.com/v1` | `whisper-1` | 付费 |
| 硅基流动 | `https://api.siliconflow.cn/v1` | `FunAudioLLM/SenseVoiceSmall` | 国内直连,注册送额度 |

界面上有「预设」按钮可一键套用。

## 已知限制(请务必了解)

1. **独占全屏无法叠加悬浮窗**:Windows 的独占全屏(exclusive fullscreen)会接管显示输出,
   悬浮字幕看不到。请把播放器设为「窗口化」或「无边框全屏」。
2. **只能抓系统整体声音**:与 Android 不同,Windows 无法按应用区分音频来源,
   回环捕获的是所选输出设备的全部声音。若想只抓某个应用,可用虚拟声卡(如 VB-CABLE)。
3. **在线识别会把声音上传到所填接口的服务商**,请自行评估隐私。
4. 离线小型模型在嘈杂多人、专业术语场景识别率有限;在线识别明显更准。
5. 背景音乐可能夹杂误识别,能量门限只能缓解。
6. 延迟:离线约 1–3 秒;在线约 2–5 秒(受接口速度影响)。
7. 在线翻译走 Google 公开接口,**中国大陆直连通常不通**。
   可以在「翻译设置」里把 Google 接口地址换成可用镜像,
   或改用「在线 · OpenAI 兼容接口」(硅基流动 / DeepSeek 等),或装离线 Argos。

## 可选:完全离线翻译

```bat
.venv\Scripts\pip install argostranslate
```

安装后「翻译引擎」保持「自动」即会优先走离线翻译(首次会下载约 100MB 语言包)。

## 测试

```bat
.venv\Scripts\python tests\smoke_test.py          # 基础检查(配置/字幕库/导出/界面)
.venv\Scripts\python tests\smoke_test.py --full   # 额外真实导入一次模型 ZIP
```

## 常见问题

**Q: 一直没有字幕?**
① 视频是否真的有声音;② 系统音量是否为 0;③ 看诊断栏的「电平」——一直是 0 说明没抓到声音,
去「设置」里换一个回环设备;④ 确认播放器不是独占全屏。

**Q: 在线识别报 401 / 404?**
401 是 Key 不对;404 检查接口地址(要以 `/v1` 结尾,程序会自动拼 `/audio/transcriptions`)。

**Q: 悬浮字幕看不见?**
确认勾选了「显示悬浮字幕」;若播放器是独占全屏,请改成窗口化。

**Q: 想提升离线识别准确率?**
在 `vst/modelman.py` 的 `MODELS` 里把 URL 换成 Vosk 大模型
(如 `vosk-model-en-us-0.22`,约 1.8GB,官方页面 https://alphacephei.com/vosk/models),
下载后用「导入本地 ZIP…」安装。

**Q: 想加更多语言?**
Vosk 有多语言模型;在线接口把界面上的「模型名」与语言对应关系按需调整即可。
当前支持英语(en)、日语(ja)、中文(cn)。

## 后续可扩展方向

- 内置播放器模式:用 mpv / VLC 播放本地视频并从播放器取音频,不受独占全屏影响
- 接入流式转写接口(如 Gemini Live / 讯飞 WebSocket),把在线延迟压到 1 秒内
- 按进程捕获音频(Windows 10 2004+ 的 Process Loopback),只抓指定播放器
- 字幕历史导出为视频外挂字幕并自动对齐时间轴
