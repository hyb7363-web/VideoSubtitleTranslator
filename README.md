# 实时视频字幕翻译(英/日 → 中)

> 当前版本 2.0：加入本地字幕库、文本翻译和个人化控制。
>
> **🖥 Windows 版已就位** —— 同一套能力的桌面实现,见 [`windows/`](windows/README.md)：
> 用 WASAPI 回环捕获系统声音,与 Android 版共用同一批 Vosk 模型(放到 `models/` 目录即可),
> 置顶悬浮字幕 / 字幕库 / 导出 / 在线识别 / 在线翻译全部对应。
> 双击 `windows/run.bat` 即可启动(自动装依赖)。

一个 Android 应用:利用系统「内录」(AudioPlaybackCapture)捕获手机上**任意应用**正在播放的视频声音,经过语音识别 + 翻译,以**悬浮字幕**的形式实时显示中文。

- 适用于 YouTube、本地播放器、浏览器等大多数能出声的视频应用
- 支持 **英语 → 中文**、**日语 → 中文**
- 两种识别方式可选:
  - **离线识别**(默认):Vosk 本地模型,免费、不联网,需下载 40~50MB 模型
  - **在线识别**:接入 OpenAI 兼容的语音转写接口(默认 Groq 的 Whisper-large-v3,有免费额度;也可填 OpenAI、硅基流动等),准确率更高、零模型下载
- 翻译同样可选:**离线 ML Kit**(默认,免费、快)或 **在线翻译**(Google 翻译公开接口,免费无需密钥)
- **字幕库**:字幕自动按会话保存到本机 SQLite,支持搜索、分页、收藏、编辑译文、复制和删除
- **导出**:TXT、SRT、VTT、JSON;SRT/VTT 支持时间偏移校准,可按会话导出
- **个人设置**:原文模式、离线翻译在线兜底、半句预览、识别灵敏度、在线分段时长、定时停止、屏幕常亮、字号、背景透明度
- **模型工具**:长按语言按钮导入 Vosk ZIP;下载使用临时目录和完整性校验,安装失败保留旧模型
- **快捷功能**:在线接口预设、密钥显示切换、文本翻译、暂停/继续、通知栏暂停/停止、离线失败时保留原文

## 工作原理

```
其他应用播放的视频音频
        │  MediaProjection + AudioPlaybackCapture(系统内录,16kHz PCM)
        ▼
   CaptureService(前台服务)
        │
        ├─ 离线模式 ── Vosk 流式识别(半句实时预览 + 整句输出)
        │
        ├─ 在线模式 ── 按说话段切分(能量检测+预卷积缓冲)
        │              → WAV 上传 /v1/audio/transcriptions → 文本
        │
        ▼
   翻译(ML Kit 离线 / Google 在线接口)
        │
        └── 输出 ──┬── OverlayHelper 悬浮字幕(叠加在视频画面上)
                   └── SubtitleBus → MainActivity 字幕历史
```

- 悬浮窗设置了 `FLAG_NOT_TOUCHABLE | FLAG_NOT_FOCUSABLE`,不遮挡视频操作
- 做了能量门限:静音超 2 秒(离线)/超 0.6 秒(在线切段)停止处理,减少把背景音乐识别成乱码
- 在线模式带 240ms 预卷积缓冲,避免每段第一个字被切掉;超 20 秒的独白强制切分

## 环境要求

| 项目 | 要求 |
|------|------|
| 手机系统 | Android 10(API 29)及以上 |
| 编译 | Android Studio(Koala 2024.1+ 内置 JDK 17),或本机装有 JDK 17 |
| 网络 | 离线模式仅首次下载模型需要;在线模式使用时需要 |

## 构建

**方式一:Android Studio(推荐)**

1. 打开 Android Studio → `Open` → 选择本目录(`VideoSubtitleTranslator`)
2. 等待 Gradle Sync 完成(首次会自动下载 Gradle 8.7 和依赖)
3. 连接手机(打开 USB 调试)→ 点 `Run`

**方式二:命令行**

```bash
./gradlew assembleDebug
# 产物:app/build/outputs/apk/debug/app-debug.apk
```

国内网络较慢时:

- `settings.gradle.kts` 内已注释好阿里云 Maven 镜像,取消注释即可
- `gradle/wrapper/gradle-wrapper.properties` 内已注释好腾讯 Gradle 镜像,取消注释即可

## 使用步骤

### 个人字幕库

每次识别完成的字幕会自动写入应用私有数据库,不依赖主页是否打开。主页的「个人字幕库」支持:

- 搜索原文或译文,按会话筛选,只看收藏,分页浏览
- 点击条目收藏、编辑译文、复制或删除
- 导出 TXT / SRT / VTT / JSON。时间轴以识别时刻估算;如果和视频有固定偏差,在「个人设置」里填写毫秒偏移

### 进阶设置

「个人设置」里的在线兜底默认关闭。开启后,离线翻译模型暂未就绪时会把文本发给在线接口;只想学习原文时可以打开「仅识别原文」。声音门限越小越灵敏,环境噪声较大时适当调高。在线最长音频段越短延迟越低,但请求次数会增加。

长按「下载英语/日语/中文模型」按钮,可从文件管理器导入已经下载的 Vosk ZIP。导入过程会先解压并验证模型完整性,不会覆盖可用的旧模型。

**离线模式(默认)**

1. 选择识别语言 → 点「下载英语/日语识别模型」,等待变为"已就绪 ✓"
2. 点「开始实时翻译」→ 系统弹窗确认 → 切到视频应用播放

**在线识别模式(更准,不下载模型)**

1. 「识别方式」选「在线识别(更准)」
2. 填入 API Key。可选项(均为 OpenAI 兼容接口):
   - **Groq**(默认):`https://api.groq.com/openai/v1` + `whisper-large-v3`,在 console.groq.com 免费注册拿 Key
   - **OpenAI 官方**:`https://api.openai.com/v1` + `whisper-1`(付费)
   - **硅基流动(国内直连)**:`https://api.siliconflow.cn/v1` + `FunAudioLLM/SenseVoiceSmall`,注册送额度
3. 点「开始实时翻译」→ 系统弹窗确认 → 切到视频应用播放

**在线翻译(可选)**

- 勾选「在线翻译」后走 Google 翻译公开接口,免费、无需密钥;国内直连可能不通,不通就取消勾选,离线的 ML Kit 翻译质量同样不错
- 两种识别模式下该开关都有效

## 已知限制(请务必了解)

1. **部分应用禁止被内录**:如果对方 App 声明了 `allowAudioPlaybackCapture="false"`(如 Netflix 及部分播放器),或播放 DRM 加密内容,系统将捕获不到任何声音——这是系统安全机制,不是本应用的 Bug。
2. **在线识别会把声音上传到所填接口的服务商**,请自行评估隐私;翻译同样。
3. 离线识别用小型模型,嘈杂多人、专业术语场景识别率有限;在线识别明显更准。
4. 背景音乐可能夹杂误识别,能量过滤只能缓解。
5. 每次点「开始」都需在系统弹窗确认一次授权(Android 系统限制)。
6. 延迟:离线约 1~3 秒;在线约 2~5 秒(受接口速度影响)。
7. 部分国产 ROM 需要额外允许:悬浮窗权限、后台运行/电池不限制(否则服务可能被杀)。

## 常见问题

**Q: 开始后一直没有字幕?**
① 视频是否真的有声音;② 换一个应用试(如系统播放器或 Chrome),排除对方禁止内录;③ 应用内"字幕历史"有内容说明识别正常,只是悬浮窗权限未生效;④ 在线模式看状态栏提示——连续失败通常是密钥错误、接口地址不对或网络不通。

**Q: 在线识别报 401/404?**
401 是 Key 不对;404 检查接口地址(注意要以 `/v1` 结尾,本应用自动拼接 `/audio/transcriptions`)。

**Q: 想提升离线识别准确率?**
在 `ModelManager.kt` 中把模型 URL 换成 Vosk 大模型(如 `vosk-model-en-us-0.22`,约 1.8GB,官方页面 https://alphacephei.com/vosk/models)。

**Q: 想加更多语言?**
Vosk 有多语言模型,ML Kit 支持约 50 种语言,在线接口把 `language` 参数换成对应 ISO 代码即可。

## 目录结构

```
VideoSubtitleTranslator/
├── app/src/main/
│   ├── AndroidManifest.xml            权限与前台服务声明
│   ├── java/com/example/videotranslator/
│   │   ├── MainActivity.kt            界面:语言/方式选择、密钥配置、启停、字幕历史
│   │   ├── CaptureService.kt          前台服务:内录→识别→翻译 流水线(含在线切段)
│   │   ├── AsrEngine.kt               Vosk 离线识别封装
│   │   ├── OnlineTranscriber.kt       OpenAI 兼容在线转写封装(含 WAV 打包)
│   │   ├── SubtitleTranslator.kt      ML Kit 离线翻译封装
│   │   ├── OnlineTranslator.kt        Google 在线翻译封装(免费、无密钥)
│   │   ├── ModelManager.kt            Vosk 模型下载/解压
│   │   ├── OverlayHelper.kt           悬浮字幕窗口
│   │   └── SubtitleBus.kt             应用内事件总线
│   └── res/                           界面布局、图标、主题
├── gradle/wrapper/                    Gradle Wrapper(8.7)
└── build.gradle.kts / settings.gradle.kts
```

## 后续可扩展方向

- **内置播放器模式**:直接用 ExoPlayer 播放本地视频并从播放器取音频,绕开系统内录,兼容性最好
- 字幕历史导出 SRT 文件,配合视频时间轴生成字幕文件
- 在线模式接入流式接口(如 Gemini Live / 讯飞 WebSocket),进一步降低延迟
- 双语字幕同时显示、字体大小/位置调节
