package com.ultraget.app.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import com.ultraget.app.engine.GDriveResolver
import com.ultraget.app.engine.KaggleResolver
import com.ultraget.app.engine.SegmentedDownloader
import com.ultraget.app.engine.SiteProfileStore
import com.ultraget.app.model.DownloadJob
import com.ultraget.app.model.DownloadStatus
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import java.util.UUID

object DownloadRepository {
    private val _jobs = MutableStateFlow<List<DownloadJob>>(emptyList())
    val jobs: StateFlow<List<DownloadJob>> = _jobs

    internal fun updateJob(job: DownloadJob) {
        val current = _jobs.value.toMutableList()
        val idx = current.indexOfFirst { it.id == job.id }
        if (idx >= 0) current[idx] = job else current.add(0, job)
        _jobs.value = current
    }

    internal fun removeJob(jobId: String) {
        _jobs.value = _jobs.value.filterNot { it.id == jobId }
    }
}

class DownloadService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var downloader: SegmentedDownloader
    private val activeTasks = mutableMapOf<String, Job>()

    override fun onCreate() {
        super.onCreate()
        downloader = SegmentedDownloader(applicationContext)
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(NOTIF_ID, buildNotification("UltraGet active"))
        when (intent?.action) {
            ACTION_ADD -> {
                val url = intent.getStringExtra(EXTRA_URL) ?: return START_STICKY
                val conns = intent.getIntExtra(EXTRA_CONNECTIONS, 8)
                val sha = intent.getStringExtra(EXTRA_SHA256)
                enqueue(url, conns, sha)
            }
            ACTION_PAUSE -> intent.getStringExtra(EXTRA_JOB_ID)?.let { pause(it) }
            ACTION_RESUME -> intent.getStringExtra(EXTRA_JOB_ID)?.let { resume(it) }
            ACTION_UPDATE_URL -> {
                val id = intent.getStringExtra(EXTRA_JOB_ID) ?: return START_STICKY
                val newUrl = intent.getStringExtra(EXTRA_URL) ?: return START_STICKY
                updateUrl(id, newUrl)
            }
            ACTION_REMOVE -> intent.getStringExtra(EXTRA_JOB_ID)?.let { remove(it) }
        }
        return START_STICKY
    }

    private fun enqueue(rawUrl: String, connections: Int, sha256: String?) {
        val id = UUID.randomUUID().toString().take(8)
        var targetUrl = rawUrl.trim()
        var name = downloader.sanitizeFilename(targetUrl.substringBefore('?').substringAfterLast('/').ifBlank { "download_$id.bin" })
        var headers = SiteProfileStore.matchHeaders(applicationContext, targetUrl)

        if (KaggleResolver.parseDatasetUrl(targetUrl) != null) {
            val resolved = KaggleResolver.resolve(applicationContext, targetUrl)
            if (resolved != null) {
                targetUrl = resolved.first
                name = resolved.second
                headers = headers + resolved.third
            }
        } else {
            GDriveResolver.resolveDirectUrl(targetUrl)?.let { direct ->
                targetUrl = direct
            }
        }

        val job = DownloadJob(
            id = id,
            url = targetUrl,
            filename = name,
            connections = connections.coerceIn(1, 16),
            expectedSha256 = sha256?.trim()?.lowercase()?.ifBlank { null },
            headers = headers
        )
        DownloadRepository.updateJob(job)
        startJob(job)
    }

    private fun startJob(job: DownloadJob) {
        val startMs = System.currentTimeMillis()
        var lastTickMs = startMs
        var lastBytes = job.downloadedBytes

        val task = scope.launch {
            var current = job.copy(status = DownloadStatus.DOWNLOADING, error = null)
            DownloadRepository.updateJob(current)
            try {
                val (finalName, shaOk) = downloader.download(
                    jobId = current.id,
                    url = current.url,
                    connections = current.connections,
                    headers = current.headers,
                    expectedSha256 = current.expectedSha256,
                    existingSegments = current.segments.takeIf { it.isNotEmpty() },
                    onProbe = { probe ->
                        current = current.copy(filename = probe.filename, totalBytes = probe.totalSize)
                        DownloadRepository.updateJob(current)
                    },
                    onSegments = { segs ->
                        current = current.copy(segments = segs)
                        DownloadRepository.updateJob(current)
                    },
                    onProgress = { downloaded, total ->
                        val now = System.currentTimeMillis()
                        val dt = (now - lastTickMs) / 1000.0
                        val speed = if (dt >= 0.4) {
                            val sp = (downloaded - lastBytes) / dt
                            lastTickMs = now
                            lastBytes = downloaded
                            sp
                        } else current.speedBps
                        current = current.copy(
                            downloadedBytes = downloaded,
                            totalBytes = total ?: current.totalBytes,
                            speedBps = speed
                        )
                        DownloadRepository.updateJob(current)
                        updateNotification("${current.filename} (${(current.progressFraction * 100).toInt()}%)")
                    },
                    onMergeProgress = { frac ->
                        current = current.copy(status = DownloadStatus.MERGING, mergeProgress = frac, speedBps = 0.0)
                        DownloadRepository.updateJob(current)
                        updateNotification("Merging ${current.filename} (${(frac * 100).toInt()}%)")
                    }
                )
                val elapsed = (System.currentTimeMillis() - startMs) / 1000.0
                current = current.copy(
                    filename = finalName,
                    status = DownloadStatus.COMPLETED,
                    speedBps = 0.0,
                    sha256Verified = shaOk,
                    elapsedSeconds = elapsed
                )
                DownloadRepository.updateJob(current)
                updateNotification("Completed: $finalName")
            } catch (_: CancellationException) {
                current = current.copy(status = DownloadStatus.PAUSED, speedBps = 0.0)
                DownloadRepository.updateJob(current)
            } catch (e: Exception) {
                current = current.copy(status = DownloadStatus.FAILED, speedBps = 0.0, error = e.message ?: "Download failed")
                DownloadRepository.updateJob(current)
            } finally {
                activeTasks.remove(current.id)
                if (activeTasks.isEmpty()) stopForeground(STOP_FOREGROUND_DETACH)
            }
        }
        activeTasks[job.id] = task
    }

    private fun pause(jobId: String) {
        activeTasks.remove(jobId)?.cancel()
    }

    private fun resume(jobId: String) {
        val job = DownloadRepository.jobs.value.firstOrNull { it.id == jobId } ?: return
        if (job.status == DownloadStatus.PAUSED || job.status == DownloadStatus.FAILED) {
            startJob(job)
        }
    }

    private fun updateUrl(jobId: String, newUrl: String) {
        val job = DownloadRepository.jobs.value.firstOrNull { it.id == jobId } ?: return
        val updated = job.copy(url = newUrl.trim(), error = null)
        DownloadRepository.updateJob(updated)
        startJob(updated)
    }

    private fun remove(jobId: String) {
        activeTasks.remove(jobId)?.cancel()
        downloader.tempDirFor(jobId).deleteRecursively()
        DownloadRepository.removeJob(jobId)
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(CHANNEL_ID, "UltraGet Downloads", NotificationManager.IMPORTANCE_LOW)
            getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
        }
    }

    private fun buildNotification(text: String): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("UltraGet")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setOnlyAlertOnce(true)
            .build()

    private fun updateNotification(text: String) {
        val mgr = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        mgr.notify(NOTIF_ID, buildNotification(text))
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        const val CHANNEL_ID = "ultraget_downloads"
        const val NOTIF_ID = 1001
        const val ACTION_ADD = "com.ultraget.ADD"
        const val ACTION_PAUSE = "com.ultraget.PAUSE"
        const val ACTION_RESUME = "com.ultraget.RESUME"
        const val ACTION_UPDATE_URL = "com.ultraget.UPDATE_URL"
        const val ACTION_REMOVE = "com.ultraget.REMOVE"
        const val EXTRA_URL = "url"
        const val EXTRA_CONNECTIONS = "connections"
        const val EXTRA_SHA256 = "sha256"
        const val EXTRA_JOB_ID = "job_id"
    }
}
