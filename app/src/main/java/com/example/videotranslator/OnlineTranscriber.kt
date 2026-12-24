package com.example.videotranslator

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.DataOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.json.JSONObject

/**
 * 在线语音识别:调用 OpenAI 兼容的 /v1/audio/transcriptions 接口。
 * 默认适配 Groq(whisper-large-v3,有免费额度),也可填 OpenAI 官方、
 * 硅基流动等任何兼容该协议的服务。
 */
class OnlineTranscriber(
    private val baseUrl: String,
    private val apiKey: String,
    private val model: String,
    private val language: String,
) {

    suspend fun transcribe(wav: ByteArray): String = withContext(Dispatchers.IO) {
        val boundary = "----SubtitleTrans" + System.currentTimeMillis()
        val conn = URL(baseUrl.trimEnd('/') + "/audio/transcriptions")
            .openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.instanceFollowRedirects = false
            conn.connectTimeout = 10000
            conn.readTimeout = 60000
            conn.doOutput = true
            conn.setRequestProperty("Authorization", "Bearer $apiKey")
            conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")

            DataOutputStream(conn.outputStream).use { out ->
                fun field(name: String, value: String) {
                    out.writeBytes("--$boundary\r\n")
                    out.writeBytes("Content-Disposition: form-data; name=\"$name\"\r\n\r\n")
                    out.write("$value\r\n".toByteArray(Charsets.UTF_8))
                }
                field("model", model)
                field(
                    "language",
                    when (language) {
                        "ja" -> "ja"
                        "cn" -> "zh"
                        else -> "en"
                    }
                )
                field("response_format", "json")

                out.writeBytes("--$boundary\r\n")
                out.writeBytes("Content-Disposition: form-data; name=\"file\"; filename=\"audio.wav\"\r\n")
                out.writeBytes("Content-Type: audio/wav\r\n\r\n")
                out.write(wav)
                out.writeBytes("\r\n")
                out.writeBytes("--$boundary--\r\n")
                out.flush()
            }

            if (conn.responseCode !in 200..299) {
                val err = runCatching {
                    conn.errorStream?.bufferedReader()?.use { reader ->
                        val chars = CharArray(300)
                        val count = reader.read(chars)
                        if (count > 0) String(chars, 0, count) else ""
                    }
                }.getOrDefault("")
                throw IOException("转写接口返回 HTTP ${conn.responseCode} $err")
            }

            val body = conn.inputStream.bufferedReader().readText()
            JSONObject(body).optString("text").trim()
        } finally {
            conn.disconnect()
        }
    }

    companion object {
        /** 把 16kHz/16bit/单声道的裸 PCM 包装成 WAV 文件字节 */
        fun toWav(
            pcm: ByteArray,
            sampleRate: Int = 16000,
            channels: Int = 1,
            bitsPerSample: Int = 16,
        ): ByteArray {
            val byteRate = sampleRate * channels * bitsPerSample / 8
            val blockAlign = channels * bitsPerSample / 8
            val dataSize = pcm.size
            return ByteBuffer.allocate(44 + dataSize)
                .order(ByteOrder.LITTLE_ENDIAN)
                .apply {
                    put("RIFF".toByteArray())
                    putInt(36 + dataSize)
                    put("WAVE".toByteArray())
                    put("fmt ".toByteArray())
                    putInt(16)
                    putShort(1) // PCM
                    putShort(channels.toShort())
                    putInt(sampleRate)
                    putInt(byteRate)
                    putShort(blockAlign.toShort())
                    putShort(bitsPerSample.toShort())
                    put("data".toByteArray())
                    putInt(dataSize)
                    put(pcm)
                }
                .array()
        }
    }
}
