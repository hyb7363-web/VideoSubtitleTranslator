package com.example.videotranslator

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import org.json.JSONArray

/**
 * 在线翻译:使用 Google 翻译的公开网页接口(client=gtx),免费、无需密钥。
 * 注意:国内网络直连可能不通,不通时请关闭“在线翻译”,离线的 ML Kit 翻译质量同样不错。
 */
object OnlineTranslator {

    suspend fun translate(text: String, sourceLang: String): String = withContext(Dispatchers.IO) {
        val sl = when (sourceLang) {
            "ja" -> "ja"
            "cn" -> "zh-CN"
            else -> "en"
        }
        val url = "https://translate.googleapis.com/translate_a/single" +
            "?client=gtx&sl=$sl&tl=zh-CN&dt=t&q=" +
            URLEncoder.encode(text, "UTF-8")

        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = 10000
            conn.readTimeout = 15000
            conn.setRequestProperty("User-Agent", "Mozilla/5.0")
            if (conn.responseCode !in 200..299) {
                error("在线翻译返回 HTTP ${conn.responseCode}")
            }
            val body = conn.inputStream.bufferedReader().readText()
            val rows = JSONArray(body).getJSONArray(0)
            val sb = StringBuilder()
            for (i in 0 until rows.length()) {
                sb.append(rows.getJSONArray(i).getString(0))
            }
            sb.toString().trim()
        } finally {
            conn.disconnect()
        }
    }
}
