package com.ultraget.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.core.content.ContextCompat
import com.ultraget.app.engine.KaggleResolver
import com.ultraget.app.service.DownloadRepository
import com.ultraget.app.service.DownloadService
import com.ultraget.app.ui.UltraGetScreen

class MainActivity : ComponentActivity() {

    private val sharedUrlState = mutableStateOf<String?>(null)

    private val notifPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { /* optional */ }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        requestNotificationPermissionIfNeeded()
        handleIncomingIntent(intent)

        setContent {
            val jobs by DownloadRepository.jobs.collectAsState()
            MaterialTheme(colorScheme = darkColorScheme()) {
                UltraGetScreen(
                    jobs = jobs,
                    initialSharedUrl = sharedUrlState.value,
                    onClearSharedUrl = { sharedUrlState.value = null },
                    hasKaggleCreds = { KaggleResolver.loadCredentials(this) != null },
                    onSaveKaggleCreds = { u, k -> KaggleResolver.saveCredentials(this, u, k) },
                    onAddDownload = { url, conns, sha ->
                        sendServiceAction(DownloadService.ACTION_ADD) {
                            putExtra(DownloadService.EXTRA_URL, url)
                            putExtra(DownloadService.EXTRA_CONNECTIONS, conns)
                            if (sha != null) putExtra(DownloadService.EXTRA_SHA256, sha)
                        }
                    },
                    onPause = { id ->
                        sendServiceAction(DownloadService.ACTION_PAUSE) {
                            putExtra(DownloadService.EXTRA_JOB_ID, id)
                        }
                    },
                    onResume = { id ->
                        sendServiceAction(DownloadService.ACTION_RESUME) {
                            putExtra(DownloadService.EXTRA_JOB_ID, id)
                        }
                    },
                    onUpdateUrl = { id, newUrl ->
                        sendServiceAction(DownloadService.ACTION_UPDATE_URL) {
                            putExtra(DownloadService.EXTRA_JOB_ID, id)
                            putExtra(DownloadService.EXTRA_URL, newUrl)
                        }
                    },
                    onRemove = { id ->
                        sendServiceAction(DownloadService.ACTION_REMOVE) {
                            putExtra(DownloadService.EXTRA_JOB_ID, id)
                        }
                    }
                )
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIncomingIntent(intent)
    }

    private fun handleIncomingIntent(intent: Intent?) {
        if (intent == null) return
        val candidate = when (intent.action) {
            Intent.ACTION_SEND -> intent.getStringExtra(Intent.EXTRA_TEXT)
            Intent.ACTION_VIEW -> intent.dataString
            else -> null
        } ?: return

        val urlMatch = Regex("""https?://\S+""").find(candidate)?.value
        if (!urlMatch.isNullOrBlank()) {
            sharedUrlState.value = urlMatch
        }
    }

    private fun sendServiceAction(action: String, extras: Intent.() -> Unit) {
        val intent = Intent(this, DownloadService::class.java).apply {
            this.action = action
            extras()
        }
        ContextCompat.startForegroundService(this, intent)
    }

    private fun requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED
            ) {
                notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }
}
