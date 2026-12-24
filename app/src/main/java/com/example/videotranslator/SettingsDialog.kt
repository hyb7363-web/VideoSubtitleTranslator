package com.example.videotranslator

import android.content.Context
import android.content.SharedPreferences
import android.text.InputType
import android.widget.*
import androidx.appcompat.app.AlertDialog

object SettingsDialog {
    fun show(context: Context, prefs: SharedPreferences, onSaved: () -> Unit) {
        val body = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 12, 32, 16)
        }
        fun toggle(label: String, key: String, default: Boolean = false): CheckBox = CheckBox(context).apply {
            text = label; isChecked = prefs.getBoolean(key, default); body.addView(this)
        }
        fun number(label: String, key: String, default: Int): EditText {
            body.addView(TextView(context).apply { text = label; setPadding(0, 20, 0, 0) })
            return EditText(context).apply {
                inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_SIGNED
                setText(prefs.getInt(key, default).toString()); body.addView(this)
            }
        }
        val original = toggle("仅识别原文（不调用翻译）", AppSettings.ORIGINAL_ONLY)
        val fallback = toggle("离线翻译不可用时允许在线兜底（会上传文本）", AppSettings.ONLINE_FALLBACK)
        val partial = toggle("翻译半句预览（关闭可减少请求）", AppSettings.PARTIAL_TRANSLATE, true)
        val screen = toggle("翻译运行时保持应用屏幕常亮", AppSettings.KEEP_SCREEN_ON)
        val sensitivity = number("声音门限 30–500（越小越灵敏，默认 100）", AppSettings.SENSITIVITY, 100)
        val segment = number("在线最长音频段 3–20 秒（短段延迟低、请求多）", AppSettings.SEGMENT_SECONDS, 8)
        val timer = number("定时停止 0–240 分钟（0 不限时，含暂停时间）", AppSettings.STOP_MINUTES, 0)
        val font = number("悬浮字幕字号 14–32", OverlayHelper.PREF_OVERLAY_FONT_SP, 20)
        val cinemaFont = number("影院字幕字号 20–64", OverlayHelper.PREF_CINEMA_FONT_SP, 34)
        val opacity = number("字幕背景不透明度 20–100%", AppSettings.OVERLAY_OPACITY, 85)
        val offset = number("SRT / VTT 时间偏移，毫秒（-600000 至 600000）", AppSettings.EXPORT_OFFSET, 0)
        body.addView(TextView(context).apply { text = "识别及定时设置下次启动生效。时间轴以识别时刻为准，必要时用偏移校准。" })
        val dialog = AlertDialog.Builder(context).setTitle("个人设置")
            .setView(ScrollView(context).apply { addView(body) })
            .setNegativeButton("取消", null).setPositiveButton("保存", null).create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val numbers = listOf(
                    Triple(sensitivity, AppSettings.SENSITIVITY, 30..500),
                    Triple(segment, AppSettings.SEGMENT_SECONDS, 3..20),
                    Triple(timer, AppSettings.STOP_MINUTES, 0..240),
                    Triple(font, OverlayHelper.PREF_OVERLAY_FONT_SP, 14..32),
                    Triple(cinemaFont, OverlayHelper.PREF_CINEMA_FONT_SP, 20..64),
                    Triple(opacity, AppSettings.OVERLAY_OPACITY, 20..100),
                    Triple(offset, AppSettings.EXPORT_OFFSET, -600000..600000))
                if (numbers.any { (view, _, range) ->
                    val valid = view.text.toString().toIntOrNull()?.let { it in range } == true
                    if (!valid) view.error = "请输入 ${range.first} 至 ${range.last}"
                    !valid
                }) return@setOnClickListener
                prefs.edit().apply {
                    putBoolean(AppSettings.ORIGINAL_ONLY, original.isChecked)
                    putBoolean(AppSettings.ONLINE_FALLBACK, fallback.isChecked)
                    putBoolean(AppSettings.PARTIAL_TRANSLATE, partial.isChecked)
                    putBoolean(AppSettings.KEEP_SCREEN_ON, screen.isChecked)
                    numbers.forEach { (view, key, _) -> putInt(key, view.text.toString().toInt()) }
                }.apply()
                onSaved(); dialog.dismiss()
            }
        }
        dialog.show()
    }
}
