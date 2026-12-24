package com.example.videotranslator

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.text.method.PasswordTransformationMethod
import android.view.View
import android.view.WindowManager
import android.widget.*
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.widget.doAfterTextChanged
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.google.android.material.materialswitch.MaterialSwitch
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.net.URI
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class MainActivity : AppCompatActivity() {
    private val prefs by lazy { getSharedPreferences(CaptureService.PREFS_NAME, MODE_PRIVATE) }
    private val history by lazy { HistoryRepository.get(this) }
    private lateinit var status: TextView
    private lateinit var current: TextView
    private lateinit var start: Button
    private lateinit var overlay: MaterialSwitch
    private lateinit var apiKey: EditText
    private lateinit var baseUrl: EditText
    private lateinit var model: EditText
    private var loadingSettings = false
    private var requestingStart = false
    private var downloading = false
    private var filter = HistoryFilter()
    private var page = 0
    private var pageEntries = emptyList<SubtitleEntry>()
    private var historyJob: Job? = null
    private var searchJob: Job? = null
    private var latestRaw = ""
    private var latestTranslation = ""
    private var pendingExport = ""
    private var pendingOverlay = false
    private var pendingModelLang = "en"
    private var modelJob: Job? = null

    private val importModel = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null && !CaptureService.isRunning && !downloading) {
            val lang = pendingModelLang
            downloading = true; updateControls()
            status.text = "正在安装${ModelManager.info(lang).label}模型…"
            modelJob = lifecycleScope.launch {
                try {
                    val result = ModelManager.importZip(applicationContext, lang, uri)
                    status.text = result.fold({ "模型已导入" }, { "导入失败：${it.message}" })
                } finally { downloading = false; updateControls(); refreshModels() }
            }
        }
    }

    private val exportLauncher = registerForActivityResult(ActivityResultContracts.CreateDocument("*/*")) { uri ->
        val filename = pendingExport
        pendingExport = ""
        if (filename.matches(Regex("export-[0-9]+\\.tmp"))) lifecycleScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    val snapshot = File(cacheDir, filename)
                    if (uri != null) {
                        contentResolver.openOutputStream(uri, "wt")?.use { out ->
                            snapshot.inputStream().use { it.copyTo(out) }
                        } ?: error("无法打开所选文件")
                    }
                    snapshot.delete()
                }
                if (uri != null) toast("导出成功")
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                withContext(Dispatchers.IO) { File(cacheDir, filename).delete() }
                toast("导出失败：${e.message}")
            }
        } else if (filename.isNotBlank()) {
            File(cacheDir, filename).delete()
        }
    }
    private val audioPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) requestNotifications() else {
            requestingStart = false; updateControls()
            toast("系统内录需要录音权限，请在应用设置中允许")
        }
    }
    private val notificationPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) {
        requestProjection()
    }
    private val projection = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        requestingStart = false
        val data = result.data
        if (result.resultCode == RESULT_OK && data != null) {
            try {
                saveSettings()
                ContextCompat.startForegroundService(this, Intent(this, CaptureService::class.java)
                    .putExtra(CaptureService.EXTRA_RESULT_CODE, result.resultCode)
                    .putExtra(CaptureService.EXTRA_RESULT_DATA, data)
                    .putExtra(CaptureService.EXTRA_LANGUAGE, selectedLanguage()))
                requestingStart = true
                status.text = "正在启动识别服务…"
            } catch (e: Exception) { toast("启动失败：${e.message}") }
        } else toast("未授权音频捕获")
        updateControls()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        status = findViewById(R.id.statusView)
        current = findViewById(R.id.currentView)
        start = findViewById(R.id.startButton)
        overlay = findViewById(R.id.overlaySwitch)
        apiKey = findViewById(R.id.etApiKey)
        baseUrl = findViewById(R.id.etBaseUrl)
        model = findViewById(R.id.etModel)
        pendingExport = savedInstanceState?.getString("pendingExport").orEmpty()
        pendingOverlay = savedInstanceState?.getBoolean("pendingOverlay") ?: false
        requestingStart = savedInstanceState?.getBoolean("requestingStart") ?: false
        pendingModelLang = savedInstanceState?.getString("pendingModelLang") ?: "en"
        loadSettings()
        bindActions()
        updateMode()
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch { history.changes.collect { refreshHistory() } }
                launch { SubtitleBus.events.collect { handleEvent(it) } }
            }
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        // 只保存私有缓存文件名，避免大段字幕超出 Binder 的状态传输大小。
        outState.putString("pendingExport", pendingExport)
        outState.putBoolean("pendingOverlay", pendingOverlay)
        outState.putBoolean("requestingStart", requestingStart)
        outState.putString("pendingModelLang", pendingModelLang)
        super.onSaveInstanceState(outState)
    }

    override fun onResume() {
        super.onResume()
        loadingSettings = true
        if (pendingOverlay) {
            prefs.edit().putBoolean(CaptureService.PREF_OVERLAY_ENABLED, Settings.canDrawOverlays(this)).apply()
            pendingOverlay = false
        }
        overlay.isChecked = prefs.getBoolean(CaptureService.PREF_OVERLAY_ENABLED, true) && Settings.canDrawOverlays(this)
        loadingSettings = false
        if (CaptureService.isRunning) {
            status.text = if (CaptureService.isPaused) "已暂停字幕" else "正在实时翻译，可切换到视频应用"
            serviceAction(CaptureService.ACTION_OVERLAY)
        }
        updateControls()
        refreshModels()
    }

    private fun button(id: Int, action: () -> Unit) = findViewById<Button>(id).setOnClickListener { action() }
    private fun checked(id: Int) = findViewById<CompoundButton>(id).isChecked
    private fun selectedLanguage() = when {
        checked(R.id.radioJa) -> "ja"
        checked(R.id.radioZh) -> "cn"
        else -> "en"
    }

    private fun loadSettings() {
        loadingSettings = true
        findViewById<RadioGroup>(R.id.languageGroup).check(when (prefs.getString(CaptureService.PREF_LANGUAGE, "en")) {
            "ja" -> R.id.radioJa; "cn" -> R.id.radioZh; else -> R.id.radioEn
        })
        findViewById<RadioGroup>(R.id.modeGroup).check(
            if (prefs.getString(CaptureService.PREF_MODE, CaptureService.MODE_OFFLINE) == CaptureService.MODE_ONLINE)
                R.id.radioOnline else R.id.radioOffline)
        apiKey.setText(prefs.getString(CaptureService.PREF_API_KEY, ""))
        baseUrl.setText(prefs.getString(CaptureService.PREF_BASE_URL, CaptureService.DEFAULT_BASE_URL))
        model.setText(prefs.getString(CaptureService.PREF_MODEL, CaptureService.DEFAULT_MODEL))
        findViewById<CheckBox>(R.id.cbOnlineTranslate).isChecked = prefs.getBoolean(CaptureService.PREF_ONLINE_TRANSLATE, false)
        overlay.isChecked = prefs.getBoolean(CaptureService.PREF_OVERLAY_ENABLED, true) && Settings.canDrawOverlays(this)
        loadingSettings = false
        renderCurrent()
    }

    private fun saveSettings() {
        if (loadingSettings) return
        prefs.edit().putString(CaptureService.PREF_LANGUAGE, selectedLanguage())
            .putString(CaptureService.PREF_MODE, if (checked(R.id.radioOnline)) CaptureService.MODE_ONLINE else CaptureService.MODE_OFFLINE)
            .putString(CaptureService.PREF_API_KEY, apiKey.text.toString().trim())
            .putString(CaptureService.PREF_BASE_URL, baseUrl.text.toString().trim().ifBlank { CaptureService.DEFAULT_BASE_URL })
            .putString(CaptureService.PREF_MODEL, model.text.toString().trim().ifBlank { CaptureService.DEFAULT_MODEL })
            .putBoolean(CaptureService.PREF_ONLINE_TRANSLATE, checked(R.id.cbOnlineTranslate))
            .apply()
    }

    private fun bindActions() {
        findViewById<RadioGroup>(R.id.languageGroup).setOnCheckedChangeListener { _, _ -> saveSettings() }
        findViewById<RadioGroup>(R.id.modeGroup).setOnCheckedChangeListener { _, _ -> saveSettings(); updateMode() }
        findViewById<CheckBox>(R.id.cbOnlineTranslate).setOnCheckedChangeListener { _, _ -> saveSettings() }
        listOf(apiKey, baseUrl, model).forEach { field -> field.doAfterTextChanged { saveSettings() } }
        overlay.setOnCheckedChangeListener { _, enabled ->
            if (!loadingSettings) {
                if (enabled && !Settings.canDrawOverlays(this)) {
                    pendingOverlay = true
                    loadingSettings = true; overlay.isChecked = false; loadingSettings = false
                    startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
                } else {
                    prefs.edit().putBoolean(CaptureService.PREF_OVERLAY_ENABLED, enabled).apply()
                    serviceAction(CaptureService.ACTION_OVERLAY)
                }
            }
        }
        button(R.id.startButton) {
            if (CaptureService.isRunning) stopService(Intent(this, CaptureService::class.java)) else startTranslation()
        }
        button(R.id.pauseButton) { serviceAction(CaptureService.ACTION_PAUSE) }
        button(R.id.modelButtonEn) { downloadModel("en") }
        button(R.id.modelButtonJa) { downloadModel("ja") }
        button(R.id.modelButtonCn) { downloadModel("cn") }
        listOf("en" to R.id.modelButtonEn, "ja" to R.id.modelButtonJa, "cn" to R.id.modelButtonCn).forEach { (lang, id) ->
            findViewById<View>(id).setOnLongClickListener {
                if (!downloading && !CaptureService.isRunning) {
                    pendingModelLang = lang
                    toast("选择对应语言的 Vosk 模型 ZIP 文件")
                    importModel.launch(arrayOf("application/zip", "application/x-zip-compressed", "application/octet-stream"))
                }
                true
            }
        }
        button(R.id.cancelDownloadButton) { modelJob?.cancel(); status.text = "模型操作已取消，原模型保留" }
        button(R.id.presetButton) { presets() }
        button(R.id.keyVisibilityButton) {
            apiKey.transformationMethod = if (apiKey.transformationMethod == null) PasswordTransformationMethod.getInstance() else null
            apiKey.setSelection(apiKey.text.length)
        }
        button(R.id.settingsButton) {
            SettingsDialog.show(this, prefs) { updateControls(); serviceAction(CaptureService.ACTION_OVERLAY) }
        }
        button(R.id.displayButton) {
            val labels = arrayOf("双语", "仅译文（无译文时显示原文）", "仅原文")
            AlertDialog.Builder(this).setTitle("字幕显示与导出内容")
                .setSingleChoiceItems(labels, prefs.getInt(AppSettings.DISPLAY_MODE, 0)) { dialog, which ->
                    prefs.edit().putInt(AppSettings.DISPLAY_MODE, which)
                        .putInt(OverlayHelper.PREF_OVERLAY_MODE, which).apply()
                    renderCurrent(); refreshHistory(); serviceAction(CaptureService.ACTION_OVERLAY); dialog.dismiss()
                }.show()
        }
        button(R.id.copyCurrentButton) { copy(current.text.toString()) }
        button(R.id.copyHistoryButton) {
            if (pageEntries.isEmpty()) toast("暂无字幕")
            else copy(pageEntries.reversed().joinToString("\n\n") { SubtitleExporter.text(it, displayMode()) })
        }
        button(R.id.sessionButton) { selectSession() }
        button(R.id.favoriteFilterButton) {
            filter = filter.copy(favorites = !filter.favorites); page = 0
            findViewById<Button>(R.id.favoriteFilterButton).text = if (filter.favorites) "只看收藏 ★" else "全部字幕"
            refreshHistory()
        }
        findViewById<EditText>(R.id.searchHistory).doAfterTextChanged {
            val query = it.toString()
            searchJob?.cancel()
            searchJob = lifecycleScope.launch { delay(250); filter = filter.copy(query = query); page = 0; refreshHistory() }
        }
        button(R.id.previousPageButton) { page = (page - 1).coerceAtLeast(0); refreshHistory() }
        button(R.id.nextPageButton) { page++; refreshHistory() }
        button(R.id.exportButton) { chooseExport() }
        button(R.id.clearHistoryButton) {
            val snapshot = filter
            AlertDialog.Builder(this).setTitle("删除当前筛选结果？")
                .setMessage("会删除所有匹配的字幕（包括其他页），此操作无法撤销。")
                .setNegativeButton("取消", null).setPositiveButton("删除") { _, _ ->
                    lifecycleScope.launch { history.clear(snapshot); page = 0; refreshHistory() }
                }.show()
        }
        button(R.id.textTranslateButton) { textTranslation() }
        button(R.id.helpButton) {
            AlertDialog.Builder(this).setTitle("使用帮助")
                .setMessage("1. 离线模式先下载识别模型；在线模式填写接口和密钥。\n2. 开始时允许录音和系统内录权限，再播放视频。\n3. 悬浮窗可拖动、缩放字号、切换原文/译文及影院模式。\n4. 历史自动保存在本机；点击条目可编辑和收藏。\n5. SRT/VTT 导出需先选一个会话，时间按识别时刻估算，非视频精确对齐。\n6. 网络慢时会丢弃最旧排队内容，优先跟上当前播放。\n\n部分应用或 DRM 内容禁止内录。首次离线翻译仍需下载 ML Kit 模型。在线接口可能收费；API Key 仅保存在应用私有设置中，不纳入系统备份。")
                .setPositiveButton("知道了", null).show()
        }
    }

    private fun startTranslation() {
        if (requestingStart || downloading) return
        saveSettings()
        if (checked(R.id.radioOnline)) {
            if (apiKey.text.isNullOrBlank()) { apiKey.error = "请输入 API Key"; return }
            val url = baseUrl.text.toString().trim().ifBlank { CaptureService.DEFAULT_BASE_URL }
            val valid = runCatching { URI(url).let { it.scheme == "https" && !it.host.isNullOrBlank() && it.userInfo == null && it.query == null && it.fragment == null } }.getOrDefault(false)
            if (!valid) { baseUrl.error = "请输入完整 HTTPS 接口地址，不含查询参数"; return }
        } else if (!ModelManager.isReady(this, selectedLanguage())) {
            toast("请先下载对应语言识别模型"); return
        }
        requestingStart = true; updateControls()
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
            audioPermission.launch(Manifest.permission.RECORD_AUDIO)
        else requestNotifications()
    }

    private fun requestNotifications() {
        if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(this,
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        else requestProjection()
    }
    private fun requestProjection() {
        projection.launch(getSystemService(MediaProjectionManager::class.java).createScreenCaptureIntent())
    }
    private fun serviceAction(action: String) {
        if (CaptureService.isRunning) startService(Intent(this, CaptureService::class.java).setAction(action))
    }
    private fun updateMode() {
        val online = checked(R.id.radioOnline)
        findViewById<View>(R.id.onlineConfigBox).visibility = if (online) View.VISIBLE else View.GONE
        listOf(R.id.modelButtonEn, R.id.modelButtonJa, R.id.modelButtonCn).forEach {
            findViewById<View>(it).visibility = if (online) View.GONE else View.VISIBLE
        }
    }
    private fun updateControls() {
        val active = CaptureService.isRunning
        start.text = if (active) "停止翻译" else if (requestingStart) "等待授权…" else "开始实时翻译"
        start.isEnabled = !requestingStart && !downloading
        findViewById<View>(R.id.cancelDownloadButton).visibility = if (downloading) View.VISIBLE else View.GONE
        findViewById<Button>(R.id.pauseButton).apply {
            isEnabled = active; text = if (CaptureService.isPaused) "继续" else "暂停"
        }
        listOf(R.id.radioEn, R.id.radioJa, R.id.radioZh, R.id.radioOnline, R.id.radioOffline,
            R.id.etApiKey, R.id.etBaseUrl, R.id.etModel, R.id.cbOnlineTranslate, R.id.presetButton,
            R.id.modelButtonEn, R.id.modelButtonJa, R.id.modelButtonCn).forEach {
            findViewById<View>(it).isEnabled = !active && !requestingStart && !downloading
        }
        if (active && prefs.getBoolean(AppSettings.KEEP_SCREEN_ON, false)) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }
    private fun refreshModels() {
        listOf("en" to R.id.modelButtonEn, "ja" to R.id.modelButtonJa, "cn" to R.id.modelButtonCn).forEach { (lang, id) ->
            findViewById<Button>(id).text = ModelManager.info(lang).label + if (ModelManager.isReady(this, lang)) " ✓" else "模型下载"
        }
    }
    private fun downloadModel(lang: String) {
        if (downloading || CaptureService.isRunning) return
        downloading = true; updateControls()
        val progress = findViewById<ProgressBar>(R.id.progressModel)
        progress.visibility = View.VISIBLE; progress.progress = 0
        status.text = "正在下载${ModelManager.info(lang).label}模型…"
        modelJob = lifecycleScope.launch {
            try {
                val result = ModelManager.download(applicationContext, lang) { percent ->
                    runOnUiThread { progress.progress = percent }
                }
                status.text = result.fold({ "模型就绪" }, { "模型下载失败：${it.message}" })
            } finally {
                downloading = false; progress.visibility = View.GONE; refreshModels(); updateControls()
            }
        }
    }
    private fun presets() {
        val names = arrayOf("Groq · whisper-large-v3", "OpenAI · whisper-1", "硅基流动 · SenseVoiceSmall")
        val urls = arrayOf(CaptureService.DEFAULT_BASE_URL, "https://api.openai.com/v1", "https://api.siliconflow.cn/v1")
        val models = arrayOf(CaptureService.DEFAULT_MODEL, "whisper-1", "FunAudioLLM/SenseVoiceSmall")
        AlertDialog.Builder(this).setTitle("选择接口预设（请填写该服务商密钥）")
            .setItems(names) { _, index ->
                if (baseUrl.text.toString().trim().trimEnd('/') != urls[index]) apiKey.setText("")
                baseUrl.setText(urls[index]); model.setText(models[index]); saveSettings()
            }.show()
    }
    private fun displayMode() = prefs.getInt(AppSettings.DISPLAY_MODE, 0).coerceIn(0, 2)
    private fun renderCurrent() {
        findViewById<Button>(R.id.displayButton).text = "显示：" + arrayOf("双语", "译文", "原文")[displayMode()]
        if (latestRaw.isNotBlank()) current.text = SubtitleExporter.text(
            SubtitleEntry(session = "", at = 0, elapsedMs = 0, raw = latestRaw,
                translated = latestTranslation, language = selectedLanguage()), displayMode())
    }
    private fun handleEvent(event: SubtitleEvent) {
        when (event) {
            is SubtitleEvent.Status -> { requestingStart = false; status.text = event.message; updateControls() }
            is SubtitleEvent.Partial -> { latestRaw = event.raw; latestTranslation = event.translated; renderCurrent() }
            is SubtitleEvent.Final -> { latestRaw = event.raw; latestTranslation = event.translated; renderCurrent() }
            is SubtitleEvent.Diag -> findViewById<TextView>(R.id.diagView).text =
                "电平 ${event.level} · 监听 ${event.capturedSec}s · 字幕 ${event.finals} · 翻译失败 ${event.translateFails}"
            is SubtitleEvent.Error -> toast(event.message)
        }
    }

    private fun refreshHistory() {
        historyJob?.cancel()
        historyJob = lifecycleScope.launch {
            try {
                val snapshot = filter
                val total = history.count(snapshot)
                page = page.coerceIn(0, ((total - 1).coerceAtLeast(0) / 100).toInt())
                pageEntries = history.query(snapshot, offset = page * 100)
                findViewById<TextView>(R.id.historyCount).text = "共 $total 条 · 第 ${page + 1} 页 · 每页最多 100 条"
                findViewById<Button>(R.id.previousPageButton).isEnabled = page > 0
                findViewById<Button>(R.id.nextPageButton).isEnabled = (page + 1) * 100 < total
                val container = findViewById<LinearLayout>(R.id.historyContainer)
                container.removeAllViews()
                val date = SimpleDateFormat("MM-dd HH:mm:ss", Locale.CHINA)
                pageEntries.forEach { entry ->
                    container.addView(TextView(this@MainActivity).apply {
                        text = (if (entry.favorite) "★ " else "") + date.format(Date(entry.at)) + " · " + entry.language +
                            "\n" + SubtitleExporter.text(entry, displayMode())
                        textSize = 15f; setPadding(16, 20, 16, 20)
                        setBackgroundResource(R.drawable.bg_subtitle_preview)
                        layoutParams = LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = 8 }
                        setOnClickListener { entryActions(entry) }
                    })
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                toast("读取历史失败：${e.message}")
            }
        }
    }
    private fun entryActions(entry: SubtitleEntry) {
        AlertDialog.Builder(this).setTitle("字幕操作").setItems(arrayOf(
            if (entry.favorite) "取消收藏" else "收藏", "编辑译文", "复制", "删除这一条")) { _, which ->
            when (which) {
                0 -> lifecycleScope.launch { history.update(entry.copy(favorite = !entry.favorite)) }
                1 -> {
                    val input = EditText(this).apply { setText(entry.translated); minLines = 3 }
                    AlertDialog.Builder(this).setTitle("编辑译文").setView(input).setNegativeButton("取消", null)
                        .setPositiveButton("保存") { _, _ ->
                            lifecycleScope.launch { history.update(entry.copy(translated = input.text.toString().trim())) }
                        }.show()
                }
                2 -> copy(SubtitleExporter.text(entry, displayMode()))
                3 -> AlertDialog.Builder(this).setTitle("删除这一条字幕？").setNegativeButton("取消", null)
                    .setPositiveButton("删除") { _, _ -> lifecycleScope.launch { history.delete(entry.id) } }.show()
            }
        }.show()
    }
    private fun selectSession() {
        lifecycleScope.launch {
            val sessions = history.sessions()
            AlertDialog.Builder(this@MainActivity).setTitle("选择会话（最近 200 个）")
                .setItems((listOf("全部会话") + sessions).toTypedArray()) { _, which ->
                    filter = filter.copy(session = sessions.getOrNull(which - 1)); page = 0
                    findViewById<Button>(R.id.sessionButton).text = filter.session ?: "全部会话"
                    refreshHistory()
                }.show()
        }
    }
    private fun chooseExport() {
        AlertDialog.Builder(this).setTitle("导出当前筛选结果（最多 10000 条）")
            .setItems(SubtitleExporter.Format.values().map { it.name }.toTypedArray()) { _, which ->
                val format = SubtitleExporter.Format.values()[which]
                if ((format == SubtitleExporter.Format.SRT || format == SubtitleExporter.Format.VTT) && filter.session == null) {
                    toast("请先选择单个会话，再导出时间轴"); selectSession(); return@setItems
                }
                val snapshot = filter
                val mode = displayMode()
                val offset = prefs.getInt(AppSettings.EXPORT_OFFSET, 0).toLong()
                lifecycleScope.launch {
                    val entries = history.query(snapshot, limit = 10001, ascending = true)
                    if (entries.isEmpty()) { toast("暂无字幕"); return@launch }
                    if (entries.size > 10000) { toast("结果超过 10000 条，请选择会话或缩小搜索范围"); return@launch }
                    pendingExport = withContext(Dispatchers.IO) {
                        val filename = "export-${System.currentTimeMillis()}.tmp"
                        File(cacheDir, filename).writeText(SubtitleExporter.export(entries, format, mode, offset))
                        filename
                    }
                    exportLauncher.launch("字幕_${SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())}.${format.extension}")
                }
            }.show()
    }
    private fun textTranslation() {
        val input = EditText(this).apply {
            hint = "输入或粘贴原文（最多 4000 字）"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
            minLines = 4
        }
        val resultView = TextView(this).apply { setTextIsSelectable(true); setPadding(20, 20, 20, 20) }
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; addView(input); addView(resultView) }
        val dialog = AlertDialog.Builder(this).setTitle("文本翻译 · ${ModelManager.info(selectedLanguage()).label} → 中文")
            .setView(ScrollView(this).apply { addView(box) }).setNegativeButton("关闭", null)
            .setNeutralButton("复制结果", null).setPositiveButton("翻译并保存", null).create()
        var job: Job? = null
        dialog.setOnDismissListener { job?.cancel() }
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener { copy(resultView.text.toString()) }
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val raw = input.text.toString().trim()
                if (raw.isEmpty() || raw.length > 4000) { input.error = "请输入 1–4000 字"; return@setOnClickListener }
                val lang = selectedLanguage()
                val online = checked(R.id.cbOnlineTranslate)
                job = lifecycleScope.launch {
                    dialog.getButton(AlertDialog.BUTTON_POSITIVE).isEnabled = false
                    resultView.text = "正在翻译…"
                    var local: SubtitleTranslator? = null
                    try {
                        val translated = when {
                            lang == "cn" -> raw
                            online -> OnlineTranslator.translate(raw, lang)
                            else -> {
                                val engine = SubtitleTranslator(lang)
                                local = engine
                                engine.ensureModel()
                                engine.translate(raw)
                            }
                        }
                        history.add(SubtitleEntry(session = "文本翻译 · " +
                            SimpleDateFormat("yyyy-MM-dd", Locale.CHINA).format(Date()), at = System.currentTimeMillis(),
                            elapsedMs = 0, raw = raw, translated = translated, language = lang))
                        resultView.text = translated
                    } catch (e: Exception) {
                        if (e is CancellationException && e !is TimeoutCancellationException) throw e
                        resultView.text = "翻译失败：${e.message}"
                    } finally {
                        local?.close()
                        dialog.getButton(AlertDialog.BUTTON_POSITIVE).isEnabled = true
                    }
                }
            }
        }
        dialog.show()
    }
    private fun copy(text: String) {
        if (text.isBlank()) { toast("暂无内容"); return }
        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("字幕", text))
        toast("已复制")
    }
    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
}
