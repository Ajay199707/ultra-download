package com.ultraget.app.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.ultraget.app.engine.KaggleResolver
import com.ultraget.app.engine.SiteProfileStore
import com.ultraget.app.model.DownloadJob
import com.ultraget.app.model.DownloadStatus
import com.ultraget.app.model.SegmentState

private val ObsidianBg = Color(0xFF090D16)
private val CanvasBg = Color(0xFF0D1321)
private val CardBg = Color(0xFF131B2E)
private val CardBorder = Color(0xFF1F2A44)
private val CyanAccent = Color(0xFF38BDF8)
private val BlueAccent = Color(0xFF2563EB)
private val MutedText = Color(0xFF94A3B8)

private fun fmtBytes(bytes: Long?): String {
    if (bytes == null) return "—"
    var v = bytes.toDouble()
    for (unit in listOf("B", "KiB", "MiB", "GiB")) {
        if (v < 1024.0 || unit == "GiB") {
            return if (unit == "B") "${v.toInt()} B" else String.format("%.1f %s", v, unit)
        }
        v /= 1024.0
    }
    return "${v} GiB"
}

private fun fmtDuration(seconds: Double?): String {
    if (seconds == null || seconds < 0) return "—"
    if (seconds < 60) return String.format("%.1fs", seconds)
    val total = seconds.toInt()
    val mins = total / 60
    val secs = total % 60
    return if (mins < 60) "${mins}m ${secs}s" else "${mins / 60}h ${mins % 60}m"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun UltraGetScreen(
    jobs: List<DownloadJob>,
    initialSharedUrl: String?,
    onClearSharedUrl: () -> Unit,
    hasKaggleCreds: () -> Boolean,
    onSaveKaggleCreds: (String, String) -> Unit,
    onAddDownload: (url: String, connections: Int, sha256: String?) -> Unit,
    onPause: (String) -> Unit,
    onResume: (String) -> Unit,
    onUpdateUrl: (String, String) -> Unit,
    onRemove: (String) -> Unit
) {
    val context = LocalContext.current
    var selectedFilter by remember { mutableStateOf("ALL") }
    var searchQuery by remember { mutableStateOf("") }
    var showAddDialog by remember { mutableStateOf(false) }
    var showBatchDialog by remember { mutableStateOf(false) }
    var showSettingsDialog by remember { mutableStateOf(false) }
    var prefillUrl by remember { mutableStateOf("") }
    var updateUrlTarget by remember { mutableStateOf<DownloadJob?>(null) }
    var kagglePromptCallback by remember { mutableStateOf<(() -> Unit)?>(null) }

    LaunchedEffect(initialSharedUrl) {
        if (!initialSharedUrl.isNullOrBlank()) {
            prefillUrl = initialSharedUrl
            showAddDialog = true
            onClearSharedUrl()
        }
    }

    val filtered = remember(jobs, selectedFilter, searchQuery) {
        val q = searchQuery.trim().lowercase()
        val byTab = when (selectedFilter) {
            "ACTIVE" -> jobs.filter { it.status == DownloadStatus.DOWNLOADING || it.status == DownloadStatus.MERGING || it.status == DownloadStatus.QUEUED }
            "PAUSED" -> jobs.filter { it.status == DownloadStatus.PAUSED }
            "DONE" -> jobs.filter { it.status == DownloadStatus.COMPLETED }
            "FAILED" -> jobs.filter { it.status == DownloadStatus.FAILED }
            else -> jobs
        }
        if (q.isBlank()) byTab else byTab.filter { it.filename.lowercase().contains(q) || it.url.lowercase().contains(q) }
    }

    val totalSpeed = jobs.filter { it.status == DownloadStatus.DOWNLOADING }.sumOf { it.speedBps }

    Scaffold(
        containerColor = CanvasBg,
        topBar = {
            TopAppBar(
                colors = TopAppBarDefaults.topAppBarColors(containerColor = ObsidianBg),
                title = {
                    Column {
                        Text("UltraGet", color = CyanAccent, fontWeight = FontWeight.Bold, fontSize = 20.sp)
                        Text(
                            "${fmtBytes(totalSpeed.toLong())}/s  •  ${jobs.count { it.status == DownloadStatus.DOWNLOADING }} active",
                            color = MutedText,
                            fontSize = 12.sp
                        )
                    }
                },
                actions = {
                    TextButton(onClick = { showBatchDialog = true }) {
                        Text("+ Batch", color = CyanAccent, fontWeight = FontWeight.SemiBold)
                    }
                    TextButton(onClick = { showSettingsDialog = true }) {
                        Text("Settings", color = MutedText, fontSize = 12.sp)
                    }
                }
            )
        },
        floatingActionButton = {
            FloatingActionButton(
                onClick = { prefillUrl = ""; showAddDialog = true },
                containerColor = BlueAccent,
                contentColor = Color.White
            ) {
                Text("+", fontSize = 22.sp, fontWeight = FontWeight.Bold)
            }
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(horizontal = 12.dp, vertical = 8.dp)
        ) {
            OutlinedTextField(
                value = searchQuery,
                onValueChange = { searchQuery = it },
                placeholder = { Text("Search downloads...", fontSize = 13.sp, color = MutedText) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth()
            )
            Spacer(Modifier.height(6.dp))
            LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                val tabs = listOf("ALL" to "All", "ACTIVE" to "Active", "PAUSED" to "Paused", "DONE" to "Done", "FAILED" to "Failed")
                items(tabs) { (key, label) ->
                    FilterChip(
                        selected = selectedFilter == key,
                        onClick = { selectedFilter = key },
                        label = { Text(label, fontSize = 12.sp) },
                        colors = FilterChipDefaults.filterChipColors(
                            selectedContainerColor = CardBg,
                            selectedLabelColor = CyanAccent,
                            labelColor = MutedText
                        )
                    )
                }
            }

            Spacer(Modifier.height(8.dp))

            if (filtered.isEmpty()) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text(
                        "No downloads yet.\nTap + or Share a link from your browser.",
                        color = MutedText,
                        fontSize = 14.sp
                    )
                }
            } else {
                LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(filtered, key = { it.id }) { job ->
                        DownloadCard(
                            job = job,
                            onPause = { onPause(job.id) },
                            onResume = { onResume(job.id) },
                            onUpdateUrl = { updateUrlTarget = job },
                            onRemove = { onRemove(job.id) }
                        )
                    }
                }
            }
        }
    }

    if (showAddDialog) {
        AddDownloadDialog(
            initialUrl = prefillUrl,
            onDismiss = { showAddDialog = false },
            onSubmit = { url, conns, sha ->
                val action = {
                    onAddDownload(url, conns, sha)
                    showAddDialog = false
                }
                if (KaggleResolver.parseDatasetUrl(url) != null && !hasKaggleCreds()) {
                    kagglePromptCallback = action
                } else {
                    action()
                }
            }
        )
    }

    if (showBatchDialog) {
        BatchDownloadDialog(
            onDismiss = { showBatchDialog = false },
            onSubmit = { urls, conns ->
                val action = {
                    urls.forEach { onAddDownload(it, conns, null) }
                    showBatchDialog = false
                }
                if (urls.any { KaggleResolver.parseDatasetUrl(it) != null } && !hasKaggleCreds()) {
                    kagglePromptCallback = action
                } else {
                    action()
                }
            }
        )
    }

    updateUrlTarget?.let { job ->
        UpdateUrlDialog(
            job = job,
            onDismiss = { updateUrlTarget = null },
            onSave = { newUrl ->
                onUpdateUrl(job.id, newUrl)
                updateUrlTarget = null
            }
        )
    }

    kagglePromptCallback?.let { pending ->
        KaggleCredsDialog(
            onDismiss = { kagglePromptCallback = null },
            onSave = { user, key ->
                onSaveKaggleCreds(user, key)
                kagglePromptCallback = null
                pending()
            }
        )
    }

    if (showSettingsDialog) {
        var autoCat by remember { mutableStateOf(SiteProfileStore.isAutoCategorize(context)) }
        var domain by remember { mutableStateOf("") }
        var auth by remember { mutableStateOf("") }
        var cookie by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { showSettingsDialog = false },
            containerColor = CardBg,
            title = { Text("UltraGet Settings", color = Color.White, fontWeight = FontWeight.Bold) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = autoCat, onCheckedChange = { autoCat = it })
                        Text("Auto-categorize downloads", color = Color.White, fontSize = 13.sp)
                    }
                    Text("Add Site Profile (optional)", color = CyanAccent, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                    OutlinedTextField(value = domain, onValueChange = { domain = it }, label = { Text("Domain (e.g. huggingface.co)") }, singleLine = true)
                    OutlinedTextField(value = auth, onValueChange = { auth = it }, label = { Text("Authorization header") }, singleLine = true)
                    OutlinedTextField(value = cookie, onValueChange = { cookie = it }, label = { Text("Cookie header") }, singleLine = true)
                }
            },
            confirmButton = {
                Button(onClick = {
                    SiteProfileStore.setAutoCategorize(context, autoCat)
                    if (domain.isNotBlank()) {
                        SiteProfileStore.saveDomainProfile(context, domain, auth, cookie)
                    }
                    showSettingsDialog = false
                }) { Text("Save") }
            },
            dismissButton = {
                TextButton(onClick = { showSettingsDialog = false }) { Text("Cancel", color = MutedText) }
            }
        )
    }
}

@Composable
private fun DownloadCard(
    job: DownloadJob,
    onPause: () -> Unit,
    onResume: () -> Unit,
    onUpdateUrl: () -> Unit,
    onRemove: () -> Unit
) {
    var showParts by remember { mutableStateOf(false) }

    val badgeColor = when (job.status) {
        DownloadStatus.DOWNLOADING -> BlueAccent
        DownloadStatus.MERGING -> Color(0xFF7C3AED)
        DownloadStatus.PAUSED -> Color(0xFFD97706)
        DownloadStatus.COMPLETED -> Color(0xFF16A34A)
        DownloadStatus.FAILED -> Color(0xFFDC2626)
        DownloadStatus.QUEUED -> Color(0xFF64748B)
    }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(CardBg)
            .border(1.dp, CardBorder, RoundedCornerShape(12.dp))
            .padding(12.dp)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = job.filename,
                color = Color.White,
                fontWeight = FontWeight.Bold,
                fontSize = 13.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
            Spacer(Modifier.width(8.dp))
            Box(
                modifier = Modifier
                    .clip(RoundedCornerShape(6.dp))
                    .background(badgeColor)
                    .padding(horizontal = 7.dp, vertical = 2.dp)
            ) {
                Text(job.status.name, color = Color.White, fontSize = 10.sp, fontWeight = FontWeight.Bold)
            }
        }

        Spacer(Modifier.height(6.dp))
        LinearProgressIndicator(
            progress = { job.progressFraction },
            modifier = Modifier
                .fillMaxWidth()
                .height(5.dp)
                .clip(RoundedCornerShape(3.dp)),
            color = CyanAccent,
            trackColor = Color(0xFF1E293B)
        )

        if (job.segments.isNotEmpty()) {
            Spacer(Modifier.height(4.dp))
            SegmentStrip(job.segments)
        }

        Spacer(Modifier.height(6.dp))
        val pct = (job.progressFraction * 100f)
        val subtitle = when (job.status) {
            DownloadStatus.DOWNLOADING -> "${String.format("%.1f", pct)}% • ${fmtBytes(job.downloadedBytes)} / ${fmtBytes(job.totalBytes)} • ${fmtBytes(job.speedBps.toLong())}/s"
            DownloadStatus.MERGING -> "Merging parts... ${String.format("%.1f", pct)}%"
            DownloadStatus.COMPLETED -> {
                val sha = if (job.sha256Verified == true) " • SHA-256 ✓" else ""
                "100% • ${fmtBytes(job.totalBytes)} • Done in ${fmtDuration(job.elapsedSeconds)}$sha"
            }
            DownloadStatus.FAILED -> "${String.format("%.1f", pct)}% • ${job.error ?: "Failed"}"
            else -> "${String.format("%.1f", pct)}% • ${fmtBytes(job.downloadedBytes)} / ${fmtBytes(job.totalBytes)}"
        }
        Text(subtitle, color = MutedText, fontSize = 11.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)

        Spacer(Modifier.height(6.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (job.segments.isNotEmpty()) {
                OutlinedButton(
                    onClick = { showParts = !showParts },
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 2.dp),
                    modifier = Modifier.height(28.dp)
                ) {
                    Text(if (showParts) "Parts ▴" else "Parts ▾", fontSize = 11.sp, color = MutedText)
                }
            }
            when (job.status) {
                DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED -> {
                    Button(
                        onClick = onPause,
                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFFD97706)),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 2.dp),
                        modifier = Modifier.height(28.dp)
                    ) { Text("Pause", fontSize = 11.sp) }
                }
                DownloadStatus.PAUSED, DownloadStatus.FAILED -> {
                    Button(
                        onClick = onResume,
                        colors = ButtonDefaults.buttonColors(containerColor = BlueAccent),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 2.dp),
                        modifier = Modifier.height(28.dp)
                    ) { Text("Resume", fontSize = 11.sp) }
                    OutlinedButton(
                        onClick = onUpdateUrl,
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 2.dp),
                        modifier = Modifier.height(28.dp)
                    ) { Text("URL", fontSize = 11.sp, color = CyanAccent) }
                }
                else -> {}
            }
            Spacer(Modifier.weight(1f))
            OutlinedButton(
                onClick = onRemove,
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 2.dp),
                modifier = Modifier.height(28.dp)
            ) { Text("✕", fontSize = 11.sp, color = MutedText) }
        }

        if (showParts && job.segments.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(8.dp))
                    .background(CanvasBg)
                    .padding(8.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                job.segments.forEach { seg ->
                    val frac = (seg.downloadedBytes.toFloat() / seg.totalBytes.coerceAtLeast(1L).toFloat()).coerceIn(0f, 1f)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("C${seg.index + 1}", color = Color.White, fontSize = 10.sp, modifier = Modifier.width(26.dp))
                        LinearProgressIndicator(
                            progress = { frac },
                            modifier = Modifier.weight(1f).height(4.dp).clip(RoundedCornerShape(2.dp)),
                            color = if (seg.completed) Color(0xFF22C55E) else CyanAccent,
                            trackColor = Color(0xFF1E293B)
                        )
                        Spacer(Modifier.width(8.dp))
                        Text("${(frac * 100).toInt()}%", color = MutedText, fontSize = 10.sp, modifier = Modifier.width(34.dp))
                    }
                }
            }
        }
    }
}

@Composable
private fun SegmentStrip(segments: List<SegmentState>) {
    Canvas(modifier = Modifier.fillMaxWidth().height(4.dp)) {
        val gap = 3.dp.toPx()
        val n = segments.size
        val segW = ((size.width - gap * (n - 1)) / n).coerceAtLeast(4f)
        segments.forEachIndexed { i, seg ->
            val x = i * (segW + gap)
            drawRect(Color(0xFF1E293B), Offset(x, 0f), Size(segW, size.height))
            val frac = (seg.downloadedBytes.toFloat() / seg.totalBytes.coerceAtLeast(1L).toFloat()).coerceIn(0f, 1f)
            if (frac > 0f) {
                val color = if (seg.completed) Color(0xFF22C55E) else CyanAccent
                drawRect(color, Offset(x, 0f), Size(segW * frac, size.height))
            }
        }
    }
}

@Composable
private fun AddDownloadDialog(
    initialUrl: String,
    onDismiss: () -> Unit,
    onSubmit: (url: String, connections: Int, sha256: String?) -> Unit
) {
    var url by remember { mutableStateOf(initialUrl) }
    var conns by remember { mutableStateOf("8") }
    var sha by remember { mutableStateOf("") }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("New Download") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(value = url, onValueChange = { url = it }, label = { Text("URL (or Kaggle link)") }, singleLine = true)
                OutlinedTextField(value = conns, onValueChange = { conns = it }, label = { Text("Connections (1-16)") }, singleLine = true)
                OutlinedTextField(value = sha, onValueChange = { sha = it }, label = { Text("SHA-256 (optional)") }, singleLine = true)
            }
        },
        confirmButton = {
            Button(onClick = {
                if (url.trim().startsWith("http")) {
                    onSubmit(url.trim(), conns.toIntOrNull()?.coerceIn(1, 16) ?: 8, sha.trim().ifBlank { null })
                }
            }) { Text("Start") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } }
    )
}

@Composable
private fun BatchDownloadDialog(
    onDismiss: () -> Unit,
    onSubmit: (urls: List<String>, connections: Int) -> Unit
) {
    var text by remember { mutableStateOf("") }
    var conns by remember { mutableStateOf("8") }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Batch URLs") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = text,
                    onValueChange = { text = it },
                    label = { Text("Paste URLs (one per line)") },
                    minLines = 4,
                    maxLines = 8
                )
                OutlinedTextField(value = conns, onValueChange = { conns = it }, label = { Text("Connections") }, singleLine = true)
            }
        },
        confirmButton = {
            Button(onClick = {
                val urls = text.lines().map { it.trim() }.filter { it.startsWith("http") }
                if (urls.isNotEmpty()) onSubmit(urls, conns.toIntOrNull()?.coerceIn(1, 16) ?: 8)
            }) { Text("Queue All") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } }
    )
}

@Composable
private fun UpdateUrlDialog(
    job: DownloadJob,
    onDismiss: () -> Unit,
    onSave: (String) -> Unit
) {
    var newUrl by remember { mutableStateOf(job.url) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Update Expired URL") },
        text = {
            OutlinedTextField(value = newUrl, onValueChange = { newUrl = it }, label = { Text("New URL") }, singleLine = true)
        },
        confirmButton = {
            Button(onClick = { if (newUrl.trim().startsWith("http")) onSave(newUrl.trim()) }) { Text("Save & Resume") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } }
    )
}

@Composable
private fun KaggleCredsDialog(
    onDismiss: () -> Unit,
    onSave: (String, String) -> Unit
) {
    var user by remember { mutableStateOf("") }
    var key by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Kaggle API Token") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Enter your Kaggle username and API key (Kaggle → Settings → API).", fontSize = 12.sp)
                OutlinedTextField(value = user, onValueChange = { user = it }, label = { Text("Username") }, singleLine = true)
                OutlinedTextField(
                    value = key,
                    onValueChange = { key = it },
                    label = { Text("API Key") },
                    visualTransformation = PasswordVisualTransformation(),
                    singleLine = true
                )
            }
        },
        confirmButton = {
            Button(onClick = {
                if (user.isNotBlank() && key.isNotBlank()) onSave(user, key)
            }) { Text("Save & Start") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } }
    )
}
