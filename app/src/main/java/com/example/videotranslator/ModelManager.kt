package com.example.videotranslator

import android.content.Context
import android.net.Uri
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.zip.ZipInputStream

/** 模型先在临时目录解压验证，再替换；安装失败时保留旧版本。 */
object ModelManager {
    data class ModelInfo(val lang: String, val label: String, val url: String, val dirName: String)
    val MODELS = mapOf(
        "en" to ModelInfo("en", "英语", "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip", "vosk-model-en"),
        "ja" to ModelInfo("ja", "日语", "https://alphacephei.com/vosk/models/vosk-model-small-ja-0.22.zip", "vosk-model-ja"),
        "cn" to ModelInfo("cn", "中文", "https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip", "vosk-model-cn"),
    )
    private val installLock = Mutex()
    fun info(lang: String) = MODELS[lang] ?: error("不支持的语言：$lang")
    fun modelDir(context: Context, lang: String): File {
        val target = File(context.filesDir, info(lang).dirName)
        val backup = File(context.filesDir, info(lang).dirName + ".backup")
        // 进程恰好在目录切换时结束，下次仍可使用完整备份。
        return if (!target.exists() && validModel(backup)) backup else target
    }
    private fun validModel(dir: File) = File(dir, "am/final.mdl").let { it.isFile && it.length() > 0 } &&
        File(dir, "conf/mfcc.conf").isFile && File(dir, "graph").isDirectory
    fun isReady(context: Context, lang: String) = validModel(modelDir(context, lang))

    suspend fun download(context: Context, lang: String, onProgress: (Int) -> Unit): Result<File> =
        install(context, lang) { zip ->
            val connection = URL(info(lang).url).openConnection() as HttpURLConnection
            try {
                connection.connectTimeout = 15000; connection.readTimeout = 30000
                if (connection.responseCode !in 200..299) error("HTTP ${connection.responseCode}")
                val total = connection.contentLengthLong
                var lastPercent = -1
                connection.inputStream.use { input -> zip.outputStream().use { output ->
                    copy(input, output) { bytes ->
                        val percent = if (total > 0) (bytes * 100 / total).toInt().coerceIn(0, 99) else 0
                        if (percent != lastPercent) { onProgress(percent); lastPercent = percent }
                    }
                } }
                if (total > 0 && zip.length() != total) error("下载不完整，请重试")
            } finally { connection.disconnect() }
        }.also { if (it.isSuccess) onProgress(100) }

    suspend fun importZip(context: Context, lang: String, uri: Uri): Result<File> =
        install(context, lang) { zip ->
            context.contentResolver.openInputStream(uri)?.use { input ->
                zip.outputStream().use { copy(input, it) }
            } ?: error("无法读取模型文件")
        }

    private suspend fun install(context: Context, lang: String, obtainZip: suspend (File) -> Unit): Result<File> =
        withContext(Dispatchers.IO) {
            installLock.withLock {
                val zip = File.createTempFile("vosk-", ".zip", context.cacheDir)
                val staging = File(context.filesDir, info(lang).dirName + ".install")
                try {
                    staging.deleteRecursively()
                    check(staging.mkdirs()) { "无法创建临时模型目录" }
                    obtainZip(zip)
                    unzip(zip, staging)
                    val entries = staging.listFiles().orEmpty()
                    val root = if (entries.size == 1 && entries[0].isDirectory) entries[0] else staging
                    check(validModel(root)) { "模型不完整：需要 am/final.mdl、conf/mfcc.conf 和 graph 目录" }
                    currentCoroutineContext().ensureActive()
                    val target = File(context.filesDir, info(lang).dirName)
                    val backup = File(context.filesDir, info(lang).dirName + ".backup")
                    if (target.exists()) {
                        check(backup.deleteRecursively()) { "无法清理旧备份" }
                        check(target.renameTo(backup)) { "无法备份旧模型" }
                    }
                    if (!root.renameTo(target)) {
                        if (!target.exists()) backup.renameTo(target)
                        error("模型安装失败，已保留旧模型")
                    }
                    backup.deleteRecursively()
                    Result.success(target)
                } catch (e: CancellationException) { throw e
                } catch (e: Exception) { Result.failure(e)
                } finally {
                    zip.delete()
                    staging.deleteRecursively()
                }
            }
        }

    private suspend fun copy(input: InputStream, output: OutputStream, onBytes: (Long) -> Unit = {}): Long {
        val buffer = ByteArray(64 * 1024)
        var total = 0L
        while (true) {
            currentCoroutineContext().ensureActive()
            val count = input.read(buffer)
            if (count < 0) break
            total += count
            check(total <= 2L * 1024 * 1024 * 1024) { "单个文件超过 2GB 限制" }
            output.write(buffer, 0, count); onBytes(total)
        }
        return total
    }

    private suspend fun unzip(zip: File, target: File) {
        val prefix = target.canonicalPath + File.separator
        var total = 0L
        var count = 0
        ZipInputStream(zip.inputStream().buffered()).use { input ->
            while (true) {
                currentCoroutineContext().ensureActive()
                val entry = input.nextEntry ?: break
                check(++count <= 100000) { "压缩包文件数量异常" }
                val out = File(target, entry.name)
                check(out.canonicalPath.startsWith(prefix)) { "模型压缩包包含非法路径" }
                if (entry.isDirectory) check(out.mkdirs() || out.isDirectory)
                else {
                    check(out.parentFile?.let { it.mkdirs() || it.isDirectory } == true)
                    out.outputStream().use { output ->
                        val before = total
                        copy(input, output) { bytes ->
                            total = before + bytes
                            check(total <= 4L * 1024 * 1024 * 1024) { "解压内容超过 4GB 限制" }
                        }
                    }
                }
                input.closeEntry()
            }
        }
    }
}
