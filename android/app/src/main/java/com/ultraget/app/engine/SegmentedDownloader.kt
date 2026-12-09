package com.ultraget.app.engine

import android.content.ContentValues
import android.content.Context
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import com.ultraget.app.model.ProbeResult
import com.ultraget.app.model.SegmentState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

class SegmentedDownloader(private val context: Context) {

    private val client = OkHttpClient.Builder()
        .followRedirects(true)
        .followSslRedirects(true)
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(8, TimeUnit.SECONDS)
        .build()

    fun tempDirFor(jobId: String): File =
        File(context.filesDir, ".ultraget_tmp/$jobId").apply { mkdirs() }

    fun sanitizeFilename(name: String, maxLen: Int = 120): String {
        val cleaned = name.replace(Regex("[<>:\"/\\\\|?*\\x00-\\x1f]"), "_").trim(' ', '.')
        if (cleaned.isEmpty()) return "download.bin"
        if (cleaned.length <= maxLen) return cleaned

        val dot = cleaned.lastIndexOf('.')
        val ext = if (dot > 0 && cleaned.length - dot <= 16) cleaned.substring(dot) else ""
        val stem = if (ext.isNotEmpty()) cleaned.substring(0, dot) else cleaned
        val hash = MessageDigest.getInstance("SHA-1")
            .digest(cleaned.toByteArray())
            .take(3)
            .joinToString("") { "%02x".format(it) }
        val keep = (maxLen - ext.length - hash.length - 1).coerceAtLeast(16)
        return "${stem.take(keep)}_$hash$ext"
    }

    suspend fun probeUrl(url: String, headers: Map<String, String> = emptyMap()): ProbeResult =
        withContext(Dispatchers.IO) {
            var finalUrl = url
            var supportsRanges = false
            var totalSize: Long? = null
            var cdHeader: String? = null
            var ctypeHeader: String? = null
            var etag: String? = null

            try {
                val headReq = Request.Builder().url(url).head().apply {
                    headers.forEach { (k, v) -> header(k, v) }
                }.build()
                client.newCall(headReq).execute().use { resp ->
                    if (resp.isSuccessful) {
                        finalUrl = resp.request.url.toString()
                        supportsRanges = resp.header("Accept-Ranges")?.contains("bytes", ignoreCase = true) == true
                        totalSize = resp.header("Content-Length")?.toLongOrNull()
                        cdHeader = resp.header("Content-Disposition")
                        ctypeHeader = resp.header("Content-Type")
                        etag = resp.header("ETag")
                    }
                }
            } catch (_: Exception) {
            }

            if (!supportsRanges || totalSize == null) {
                val rangeReq = Request.Builder().url(finalUrl).header("Range", "bytes=0-0").apply {
                    headers.forEach { (k, v) -> header(k, v) }
                }.build()
                client.newCall(rangeReq).execute().use { resp ->
                    if (!resp.isSuccessful) error("HTTP ${resp.code}")
                    finalUrl = resp.request.url.toString()
                    if (resp.code == 206) {
                        supportsRanges = true
                        val cr = resp.header("Content-Range")
                        totalSize = cr?.substringAfterLast('/')?.toLongOrNull() ?: totalSize
                    } else {
                        totalSize = resp.header("Content-Length")?.toLongOrNull() ?: totalSize
                    }
                    cdHeader = resp.header("Content-Disposition") ?: cdHeader
                    ctypeHeader = resp.header("Content-Type") ?: ctypeHeader
                    etag = resp.header("ETag") ?: etag
                }
            }

            val parsedCd = parseContentDisposition(cdHeader)
            var filename = parsedCd ?: filenameFromUrl(finalUrl)
            if (parsedCd == null && !filename.contains('.')) {
                val ext = inferExtension(ctypeHeader)
                if (ext.isNotEmpty()) filename = sanitizeFilename("$filename$ext")
            }

            ProbeResult(url, finalUrl, filename, totalSize, supportsRanges, etag)
        }

    fun computeSegments(totalSize: Long, connections: Int, minSegSize: Long = 256 * 1024): List<SegmentState> {
        if (totalSize <= 0L) return emptyList()
        val maxPossible = (totalSize / minSegSize).coerceAtLeast(1L).toInt()
        val count = connections.coerceIn(1, maxPossible)
        val chunk = totalSize / count
        val list = ArrayList<SegmentState>(count)
        var start = 0L
        for (i in 0 until count) {
            val end = if (i == count - 1) totalSize - 1 else start + chunk - 1
            list.add(SegmentState(i, start, end))
            start = end + 1
        }
        return list
    }

    suspend fun download(
        jobId: String,
        url: String,
        connections: Int,
        headers: Map<String, String>,
        expectedSha256: String?,
        existingSegments: List<SegmentState>?,
        onProbe: (ProbeResult) -> Unit,
        onSegments: (List<SegmentState>) -> Unit,
        onProgress: (Long, Long?) -> Unit,
        onMergeProgress: (Float) -> Unit
    ): Pair<String, Boolean?> = withContext(Dispatchers.IO) {
        val probe = probeUrl(url, headers)
        onProbe(probe)

        val jobDir = tempDirFor(jobId)
        val totalSize = probe.totalSize

        if (probe.supportsRanges && totalSize != null && totalSize > 0L) {
            val segments = (if (!existingSegments.isNullOrEmpty() &&
                existingSegments.sumOf { it.totalBytes } == totalSize
            ) {
                existingSegments
            } else {
                computeSegments(totalSize, connections)
            }).toMutableList()
            onSegments(segments.toList())

            val totalDownloaded = AtomicLong(segments.sumOf { it.downloadedBytes })
            if (totalDownloaded.get() > 0) onProgress(totalDownloaded.get(), totalSize)

            val activeCap = AtomicInteger(segments.size)
            val activeWorkers = AtomicInteger(segments.size)
            val stealLock = Any()

            coroutineScope {
                segments.toList().map { initialSeg ->
                    async {
                        var currentSeg: SegmentState? = initialSeg
                        try {
                            while (currentSeg != null) {
                                val seg = currentSeg
                                downloadSegment(
                                    url = probe.finalUrl,
                                    seg = seg,
                                    partFile = File(jobDir, "${probe.filename}.part.${seg.index}"),
                                    headers = headers,
                                    maxRetries = 10,
                                    activeCap = activeCap
                                ) { delta ->
                                    onProgress(totalDownloaded.addAndGet(delta), totalSize)
                                }
                                if (activeWorkers.get() > activeCap.get()) break
                                currentSeg = synchronized(stealLock) {
                                    stealSegment(segments)?.also {
                                        onSegments(segments.toList())
                                    }
                                }
                            }
                        } finally {
                            activeWorkers.decrementAndGet()
                        }
                    }
                }.awaitAll()
            }

            val orderedSegments = synchronized(stealLock) { segments.sortedBy { it.start } }
            val mergedFile = File(jobDir, "${probe.filename}.merged")
            mergeParts(jobDir, probe.filename, orderedSegments, mergedFile, totalSize, onMergeProgress)

            val shaOk = expectedSha256?.let { expected ->
                val ok = verifySha256(mergedFile, expected)
                if (!ok) error("SHA-256 mismatch")
                true
            }

            exportToDownloads(mergedFile, probe.filename)
            jobDir.deleteRecursively()
            probe.filename to shaOk
        } else {
            onSegments(emptyList())
            val outFile = File(jobDir, probe.filename)
            val req = Request.Builder().url(probe.finalUrl).apply {
                headers.forEach { (k, v) -> header(k, v) }
            }.build()
            var writtenTotal = 0L
            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) error("HTTP ${resp.code}")
                val body = resp.body ?: error("Empty response body")
                body.byteStream().use { input ->
                    FileOutputStream(outFile).use { output ->
                        val buf = ByteArray(64 * 1024)
                        while (isActive) {
                            val read = input.read(buf)
                            if (read == -1) break
                            output.write(buf, 0, read)
                            writtenTotal += read
                            onProgress(writtenTotal, totalSize)
                        }
                    }
                }
            }
            val shaOk = expectedSha256?.let { expected ->
                val ok = verifySha256(outFile, expected)
                if (!ok) error("SHA-256 mismatch")
                true
            }
            exportToDownloads(outFile, probe.filename)
            jobDir.deleteRecursively()
            probe.filename to shaOk
        }
    }

    private fun stealSegment(
        segments: MutableList<SegmentState>,
        minStealBytes: Long = 512 * 1024L
    ): SegmentState? {
        var best: SegmentState? = null
        var bestRem = 0L
        for (s in segments) {
            if (s.completed) continue
            val rem = s.end - s.current + 1
            if (rem > bestRem) {
                bestRem = rem
                best = s
            }
        }
        val victim = best ?: return null
        if (bestRem < minStealBytes * 2) return null

        val mid = victim.current + (bestRem / 2)
        val stolen = SegmentState(index = segments.size, start = mid, end = victim.end)
        victim.end = mid - 1
        segments.add(stolen)
        return stolen
    }

    private class RetryAfterException(val delayMs: Long, message: String) : Exception(message)

    private suspend fun downloadSegment(
        url: String,
        seg: SegmentState,
        partFile: File,
        headers: Map<String, String>,
        maxRetries: Int,
        activeCap: AtomicInteger,
        onBytes: (Long) -> Unit
    ) {
        if (seg.completed || seg.current > seg.end) {
            seg.completed = true
            return
        }
        var attempt = 0
        while (attempt <= maxRetries) {
            if (seg.current > seg.end) {
                seg.completed = true
                return
            }
            var bytesInAttempt = 0L
            try {
                val req = Request.Builder()
                    .url(url)
                    .header("Range", "bytes=${seg.current}-${seg.end}")
                    .apply { headers.forEach { (k, v) -> header(k, v) } }
                    .build()

                client.newCall(req).execute().use { resp ->
                    if (resp.code == 429 || resp.code == 503) {
                        val ra = resp.header("Retry-After")?.toLongOrNull() ?: 3L
                        throw RetryAfterException(ra.coerceIn(1L, 30L) * 1000L, "HTTP ${resp.code}")
                    }
                    if (resp.code !in listOf(200, 206)) error("HTTP ${resp.code}")
                    val body = resp.body ?: error("Empty segment body")
                    val append = partFile.exists() && seg.downloadedBytes > 0
                    FileOutputStream(partFile, append).use { out ->
                        body.byteStream().use { input ->
                            val buf = ByteArray(64 * 1024)
                            while (seg.current <= seg.end) {
                                val read = input.read(buf)
                                if (read == -1) break
                                val remaining = (seg.end - seg.current + 1).toInt()
                                if (remaining <= 0) break
                                val toWrite = minOf(read, remaining)
                                out.write(buf, 0, toWrite)
                                seg.current += toWrite
                                bytesInAttempt += toWrite
                                onBytes(toWrite.toLong())
                            }
                        }
                    }
                }
                seg.completed = true
                return
            } catch (ce: CancellationException) {
                throw ce
            } catch (ra: RetryAfterException) {
                activeCap.updateAndGet { cur -> maxOf(2, cur / 2) }
                attempt++
                if (attempt > maxRetries) throw ra
                delay(ra.delayMs)
            } catch (e: Exception) {
                if (bytesInAttempt > 0L) attempt = 0 else attempt++
                if (attempt > maxRetries) throw e
                delay(minOf(15_000L, (1L shl minOf(attempt, 4)) * 1000L))
            }
        }
    }

    private fun mergeParts(
        jobDir: File,
        filename: String,
        segments: List<SegmentState>,
        mergedFile: File,
        totalSize: Long,
        onMergeProgress: (Float) -> Unit
    ) {
        var merged = 0L
        val buf = ByteArray(4 * 1024 * 1024)
        FileOutputStream(mergedFile).use { out ->
            for (seg in segments) {
                val p = File(jobDir, "$filename.part.${seg.index}")
                if (!p.exists()) continue
                FileInputStream(p).use { input ->
                    while (true) {
                        val read = input.read(buf)
                        if (read == -1) break
                        out.write(buf, 0, read)
                        merged += read
                        if (totalSize > 0) onMergeProgress((merged.toFloat() / totalSize.toFloat()).coerceIn(0f, 1f))
                    }
                }
                p.delete()
            }
        }
        onMergeProgress(1f)
    }

    private fun exportToDownloads(source: File, displayName: String) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, displayName)
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val resolver = context.contentResolver
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: error("Failed to create MediaStore entry")
            resolver.openOutputStream(uri)?.use { out ->
                FileInputStream(source).use { input -> input.copyTo(out, 4 * 1024 * 1024) }
            }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
        } else {
            @Suppress("DEPRECATION")
            val dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
            dir.mkdirs()
            source.copyTo(File(dir, displayName), overwrite = true)
        }
    }

    private fun verifySha256(file: File, expectedHex: String): Boolean {
        val digest = MessageDigest.getInstance("SHA-256")
        val buf = ByteArray(1024 * 1024)
        FileInputStream(file).use { input ->
            while (true) {
                val read = input.read(buf)
                if (read == -1) break
                digest.update(buf, 0, read)
            }
        }
        val actual = digest.digest().joinToString("") { "%02x".format(it) }
        return actual.equals(expectedHex.trim(), ignoreCase = true)
    }

    private fun parseContentDisposition(cd: String?): String? {
        if (cd.isNullOrBlank()) return null
        val match = Regex("""filename="?([^";]+)"?""", RegexOption.IGNORE_CASE).find(cd)
        return match?.groupValues?.get(1)?.let { sanitizeFilename(URLDecoder.decode(it, "UTF-8")) }
    }

    private fun filenameFromUrl(url: String): String {
        val path = url.substringBefore('?').substringAfterLast('/')
        return if (path.isNotBlank()) sanitizeFilename(URLDecoder.decode(path, "UTF-8")) else "download.bin"
    }

    private fun inferExtension(contentType: String?): String {
        val ctype = contentType?.substringBefore(';')?.trim()?.lowercase() ?: return ""
        return when (ctype) {
            "application/zip", "application/x-zip-compressed" -> ".zip"
            "application/x-rar-compressed", "application/vnd.rar" -> ".rar"
            "application/x-7z-compressed" -> ".7z"
            "application/pdf" -> ".pdf"
            "video/mp4" -> ".mp4"
            "video/x-matroska" -> ".mkv"
            "audio/mpeg" -> ".mp3"
            else -> ""
        }
    }
}
