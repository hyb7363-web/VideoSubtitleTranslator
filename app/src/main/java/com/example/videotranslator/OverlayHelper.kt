package com.example.videotranslator

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.HorizontalScrollView
import android.widget.TextView
import kotlin.math.abs

/**
 * 悬浮字幕 v2:
 * - 字幕卡片可拖动到任意位置(位置自动记忆),带工具栏:
 *   A−/A+ 调字号、原文/双语切换、暂停/继续、最小化成气泡、停止
 * - 最小化后变成小圆气泡,拖到不挡视频的位置,点一下恢复
 * - 字号、显示模式、位置都保存在 SharedPreferences
 */
class OverlayHelper(
    private val context: Context,
    private val commands: Commands,
) {

    interface Commands {
        fun onFontDelta(delta: Int)
        fun onCycleDisplayMode()
        fun onTogglePause()
        fun onToggleCinema()
        fun onStop()
    }

    companion object {
        const val PREF_OVERLAY_FONT_SP = "overlay_font_sp"
        const val PREF_OVERLAY_MODE = "overlay_mode"
        const val PREF_OVERLAY_CARD_X = "overlay_card_x"
        const val PREF_OVERLAY_CARD_Y = "overlay_card_y"
        const val PREF_CINEMA_FONT_SP = "cinema_font_sp"
        const val MODE_BILINGUAL = 0
        const val MODE_ZH_ONLY = 1
        const val MODE_RAW_ONLY = 2
    }

    private val prefs =
        context.getSharedPreferences(CaptureService.PREFS_NAME, Context.MODE_PRIVATE)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val screenW get() = context.resources.displayMetrics.widthPixels
    private val screenH get() = context.resources.displayMetrics.heightPixels

    private var card: LinearLayout? = null
    private var rawView: TextView? = null
    private var zhView: TextView? = null
    private var pauseBtn: TextView? = null
    private var hintView: TextView? = null
    private var bubble: TextView? = null
    private var bubbleParams: WindowManager.LayoutParams? = null
    private var cinema: LinearLayout? = null
    private var cinemaView: TextView? = null

    private var paused = false
    private var lastRaw: String? = null
    private var lastZh: String? = null

    private val windowManager: WindowManager
        get() = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager

    fun show() {
        if (!Settings.canDrawOverlays(context)) return
        mainHandler.post { attachCard(null, null) }
    }

    fun hide() {
        mainHandler.post {
            detachCard()
            detachBubble()
            detachCinema()
        }
    }

    fun update(raw: String?, translated: String?) {
        mainHandler.post {
            lastRaw = raw
            lastZh = translated
            applyText()
        }
    }

    fun setPaused(value: Boolean) {
        paused = value
        mainHandler.post { pauseBtn?.text = if (value) "▶" else "⏸" }
    }

    fun applyFontSize(sp: Int) {
        mainHandler.post {
            if (cinema != null) cinemaView?.textSize = sp.toFloat()
            else zhView?.textSize = sp.toFloat()
        }
    }

    fun applyDisplayMode() {
        mainHandler.post { applyText() }
    }

    private fun applyText() {
        if (!lastRaw.isNullOrBlank() || !lastZh.isNullOrBlank()) {
            hintView?.visibility = View.GONE
        }
        val mode = prefs.getInt(PREF_OVERLAY_MODE, MODE_BILINGUAL)
        rawView?.visibility =
            if (mode == MODE_BILINGUAL && !lastRaw.isNullOrBlank()) View.VISIBLE else View.GONE
        zhView?.visibility = View.VISIBLE
        rawView?.text = lastRaw.orEmpty()
        zhView?.text = if (mode == MODE_RAW_ONLY) lastRaw.orEmpty() else lastZh.orEmpty().ifBlank { lastRaw.orEmpty() }
        cinemaView?.text = when (mode) {
            MODE_RAW_ONLY -> lastRaw.orEmpty()
            MODE_ZH_ONLY -> lastZh.orEmpty().ifBlank { lastRaw.orEmpty() }
            else -> listOf(lastRaw.orEmpty(), lastZh.orEmpty()).filter { it.isNotBlank() }.distinct().joinToString("\n")
        }
    }

    // ---------- 字幕卡片 ----------

    private fun attachCard(atX: Int?, atY: Int?) {
        if (card != null) return
        val fontSize = prefs.getInt(PREF_OVERLAY_FONT_SP, 20)

        fun toolButton(label: String, onClick: () -> Unit): TextView =
            TextView(context).apply {
                text = label
                setTextColor(Color.parseColor("#DDE5EE"))
                textSize = 13f
                setPadding(dp(10), dp(2), dp(10), dp(2))
                setOnClickListener { onClick() }
            }

        val toolbar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
            addView(toolButton("A−") { commands.onFontDelta(-2) })
            addView(toolButton("A+") { commands.onFontDelta(2) })
            addView(toolButton("原文/译文") { commands.onCycleDisplayMode() })
            val pause = toolButton(if (paused) "▶" else "⏸") { commands.onTogglePause() }
            pauseBtn = pause
            addView(pause)
            addView(toolButton("大字") { commands.onToggleCinema() })
            addView(toolButton("气泡") { minimizeToBubble() })
            addView(toolButton("✕") { commands.onStop() })
        }

        val raw = TextView(context).apply {
            setTextColor(Color.parseColor("#B9C6D6"))
            textSize = 13f
            visibility = View.GONE
        }
        val zh = TextView(context).apply {
            setTextColor(Color.WHITE)
            textSize = fontSize.toFloat()
            typeface = Typeface.DEFAULT_BOLD
            setShadowLayer(dp(3f), 0f, 0f, Color.BLACK)
        }

        val container = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(6), dp(14), dp(10))
            background = GradientDrawable().apply {
                setColor(Color.argb(prefs.getInt(AppSettings.OVERLAY_OPACITY, 85).coerceIn(20, 100) * 255 / 100, 16, 16, 21))
                cornerRadius = dp(14f)
            }
        }
        container.addView(HorizontalScrollView(context).apply { addView(toolbar) })
        container.addView(raw)
        container.addView(zh)
        container.addView(
            TextView(context).apply {
                setTextColor(Color.parseColor("#8FA0B3"))
                textSize = 12f
                visibility = View.GONE
            }.also { hintView = it }
        )

        val params = WindowManager.LayoutParams(
            (screenW - dp(24)).coerceAtLeast(dp(100)),
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
            PixelFormat.TRANSLUCENT,
        )
        if (atX != null && atY != null) {
            params.gravity = Gravity.TOP or Gravity.START
            params.x = atX.coerceIn(0, screenW - dp(60))
            params.y = atY.coerceIn(0, screenH - dp(60))
        } else {
            val savedX = prefs.getInt(PREF_OVERLAY_CARD_X, Int.MIN_VALUE)
            if (savedX == Int.MIN_VALUE) {
                params.gravity = Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL
                params.y = dp(56)
            } else {
                params.gravity = Gravity.TOP or Gravity.START
                params.x = savedX.coerceIn(0, screenW - dp(60))
                params.y =
                    prefs.getInt(PREF_OVERLAY_CARD_Y, 0).coerceIn(0, screenH - dp(60))
            }
        }

        container.setOnTouchListener(
            makeDragHandler(params) {
                prefs.edit()
                    .putInt(PREF_OVERLAY_CARD_X, params.x)
                    .putInt(PREF_OVERLAY_CARD_Y, params.y)
                    .apply()
            }
        )
        runCatching { windowManager.addView(container, params) }
        card = container
        rawView = raw
        zhView = zh
        applyText()
    }

    /** 在字幕框上显示提示(如“没抓到声音”“翻译失败”);传 null 清除 */
    fun setHint(message: String?) {
        mainHandler.post {
            hintView?.visibility = if (message.isNullOrBlank()) View.GONE else View.VISIBLE
            hintView?.text = message.orEmpty()
        }
    }

    private fun detachCard() {
        val view = card ?: return
        card = null
        rawView = null
        zhView = null
        pauseBtn = null
        hintView = null
        runCatching { windowManager.removeView(view) }
    }

    private fun minimizeToBubble() {
        val view = card ?: return
        val loc = IntArray(2)
        view.getLocationOnScreen(loc)
        detachCard()
        attachBubble(loc[0], loc[1])
    }

    // ---------- 影院大字幕 ----------

    fun isCinemaShowing(): Boolean = cinema != null

    fun showCinema() {
        mainHandler.post {
            saveCardPos()
            detachCard()
            attachCinema()
        }
    }

    fun hideCinema() {
        mainHandler.post {
            detachCinema()
            attachCard(null, null)
        }
    }

    private fun saveCardPos() {
        val view = card ?: return
        val loc = IntArray(2)
        view.getLocationOnScreen(loc)
        prefs.edit()
            .putInt(PREF_OVERLAY_CARD_X, loc[0])
            .putInt(PREF_OVERLAY_CARD_Y, loc[1])
            .apply()
    }

    private fun attachCinema() {
        if (cinema != null) return
        val fontSp = prefs.getInt(PREF_CINEMA_FONT_SP, 34)

        fun toolButton(label: String, onClick: () -> Unit): TextView =
            TextView(context).apply {
                text = label
                setTextColor(Color.parseColor("#DDE5EE"))
                textSize = 13f
                setPadding(dp(10), dp(2), dp(10), dp(2))
                setOnClickListener { onClick() }
            }

        val toolbar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            addView(toolButton("A−") { commands.onFontDelta(-2) })
            addView(toolButton("A+") { commands.onFontDelta(2) })
            addView(toolButton("还原") { commands.onToggleCinema() })
        }

        val zh = TextView(context).apply {
            setTextColor(Color.WHITE)
            textSize = fontSp.toFloat()
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
            setShadowLayer(dp(4f), 0f, 0f, Color.BLACK)
        }

        val container = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(20), dp(8), dp(20), dp(14))
            background = GradientDrawable().apply {
                setColor(Color.argb(prefs.getInt(AppSettings.OVERLAY_OPACITY, 85).coerceIn(20, 100) * 255 / 100, 0, 0, 0))
                cornerRadius = dp(10f)
            }
        }
        container.addView(toolbar)
        container.addView(zh)

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
            PixelFormat.TRANSLUCENT,
        )
        params.gravity = Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL
        params.y = dp(16)

        // 全宽横条:垂直方向可拖动,水平无意义
        container.setOnTouchListener(makeDragHandler(params))
        runCatching { windowManager.addView(container, params) }
        cinema = container
        cinemaView = zh
        applyText()
    }

    private fun detachCinema() {
        val view = cinema ?: return
        cinema = null
        cinemaView = null
        runCatching { windowManager.removeView(view) }
    }

    // ---------- 悬浮气泡 ----------

    private fun attachBubble(atX: Int, atY: Int) {
        if (bubble != null) return
        val tv = TextView(context).apply {
            text = "译"
            setTextColor(Color.WHITE)
            textSize = 16f
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(Color.parseColor("#CC1E6FEB"))
            }
        }
        val params = WindowManager.LayoutParams(
            dp(52),
            dp(52),
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
            PixelFormat.TRANSLUCENT,
        )
        params.gravity = Gravity.TOP or Gravity.START
        params.x = atX.coerceIn(0, screenW - dp(52))
        params.y = atY.coerceIn(0, screenH - dp(52))

        tv.setOnTouchListener(
            makeDragHandler(params, onClick = { expandFromBubble() })
        )
        runCatching { windowManager.addView(tv, params) }
        bubble = tv
        bubbleParams = params
    }

    private fun detachBubble() {
        val view = bubble ?: return
        bubble = null
        bubbleParams = null
        runCatching { windowManager.removeView(view) }
    }

    private fun expandFromBubble() {
        val params = bubbleParams ?: return
        detachBubble()
        attachCard(params.x, params.y)
    }

    // ---------- 拖动 ----------

    /**
     * 统一的拖动处理:按下即把窗口转为屏幕绝对坐标(便于移动),
     * 超过滑动阈值算拖动,结束时回调 onDragEnd;未移动视为点击回调 onClick。
     */
    @SuppressLint("ClickableViewAccessibility")
    private fun makeDragHandler(
        params: WindowManager.LayoutParams,
        onClick: () -> Unit = {},
        onDragEnd: (moved: Boolean) -> Unit = {},
    ): View.OnTouchListener {
        val slop = dp(6)
        var downRawX = 0f
        var downRawY = 0f
        var baseX = 0
        var baseY = 0
        var moved = false
        return View.OnTouchListener { view, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    val loc = IntArray(2)
                    view.getLocationOnScreen(loc)
                    params.gravity = Gravity.TOP or Gravity.START
                    params.x = loc[0]
                    params.y = loc[1]
                    runCatching { windowManager.updateViewLayout(view, params) }
                    downRawX = ev.rawX
                    downRawY = ev.rawY
                    baseX = loc[0]
                    baseY = loc[1]
                    moved = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (ev.rawX - downRawX).toInt()
                    val dy = (ev.rawY - downRawY).toInt()
                    if (!moved && (abs(dx) > slop || abs(dy) > slop)) moved = true
                    if (moved) {
                        params.x =
                            (baseX + dx).coerceIn(0, (screenW - view.width.coerceAtLeast(dp(40))).coerceAtLeast(0))
                        params.y =
                            (baseY + dy).coerceIn(0, (screenH - view.height.coerceAtLeast(dp(40))).coerceAtLeast(0))
                        runCatching { windowManager.updateViewLayout(view, params) }
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (moved) onDragEnd(true) else onClick()
                    true
                }
                else -> true
            }
        }
    }

    private fun dp(value: Int): Int = (value * context.resources.displayMetrics.density).toInt()

    private fun dp(value: Float): Float = value * context.resources.displayMetrics.density
}
