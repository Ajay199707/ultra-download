package com.ultraget.app.model

enum class DownloadStatus {
    QUEUED,
    DOWNLOADING,
    MERGING,
    PAUSED,
    COMPLETED,
    FAILED
}

data class SegmentState(
    val index: Int,
    val start: Long,
    @Volatile var end: Long,
    @Volatile var current: Long = start,
    @Volatile var completed: Boolean = false
) {
    val totalBytes: Long get() = (end - start + 1).coerceAtLeast(0L)
    val downloadedBytes: Long get() = (current - start).coerceAtLeast(0L)
}

data class ProbeResult(
    val url: String,
    val finalUrl: String,
    val filename: String,
    val totalSize: Long?,
    val supportsRanges: Boolean,
    val etag: String? = null
)

data class DownloadJob(
    val id: String,
    val url: String,
    val filename: String,
    val status: DownloadStatus = DownloadStatus.QUEUED,
    val totalBytes: Long? = null,
    val downloadedBytes: Long = 0L,
    val speedBps: Double = 0.0,
    val mergeProgress: Float = 0f,
    val connections: Int = 8,
    val expectedSha256: String? = null,
    val sha256Verified: Boolean? = null,
    val elapsedSeconds: Double? = null,
    val error: String? = null,
    val segments: List<SegmentState> = emptyList(),
    val headers: Map<String, String> = emptyMap()
) {
    val progressFraction: Float
        get() = when {
            status == DownloadStatus.MERGING -> mergeProgress.coerceIn(0f, 1f)
            status == DownloadStatus.COMPLETED -> 1f
            totalBytes != null && totalBytes > 0L -> (downloadedBytes.toFloat() / totalBytes.toFloat()).coerceIn(0f, 1f)
            else -> 0f
        }
}
