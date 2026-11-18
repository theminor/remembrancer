package com.remembrancer.mobile.ui

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.remembrancer.mobile.SettingsStore
import com.remembrancer.mobile.net.ApiClient
import com.remembrancer.mobile.net.JobInfo
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private fun statusColor(s: String): Color = when (s) {
    "sent" -> Color(0xFF1B7F3B)
    "failed" -> Color(0xFFB00020)
    "gone" -> Color.Gray
    "queued" -> Color(0xFFB26A00)
    else -> Color(0xFFB26A00)  // in-flight stages
}

private fun stageSummary(j: JobInfo): String {
    if (j.stages.isEmpty()) return when (j.status) {
        "queued" -> "waiting for the server to pick it up"
        "transcribing" -> "transcribing audio..."
        else -> j.status
    }
    // server stamps ISO local times ("2026-11-17T21:48:26"): keep HH:mm
    return j.stages.entries.sortedBy { it.value }
        .joinToString(" - ") { (stage, t) -> "$stage ${t.substringAfter('T').take(5)}" }
}

@Composable
fun JobsTab() {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var jobs by remember { mutableStateOf(listOf<JobInfo>()) }
    var err by remember { mutableStateOf<String?>(null) }
    var server by remember { mutableStateOf<String?>(null) }

    suspend fun load() {
        try {
            val s = SettingsStore(ctx).first().serverUrl
            server = s
            jobs = ApiClient(s).jobs()
            err = null
        } catch (e: Exception) {
            err = "server unreachable: ${e.message}"
        }
    }
    LaunchedEffect(Unit) {
        // auto-refresh while anything is in flight; quiet otherwise
        while (true) {
            load()
            val active = jobs.any {
                it.status in setOf("queued", "transcribing", "cleaning",
                                   "extracting", "drafting", "delivering")
            }
            kotlinx.coroutines.delay(if (active) 4000 else 20000)
        }
    }

    LazyColumn(modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp)) {
        item {
            Row(horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
                Text("Jobs", style = MaterialTheme.typography.headlineSmall)
                TextButton(onClick = { scope.launch { load() } }) { Text("Refresh") }
            }
            err?.let { Text(it, color = Color(0xFFB00020),
                            style = MaterialTheme.typography.bodySmall) }
        }
        items(jobs, key = { it.job_id }) { j ->
            Card(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                Column(Modifier.padding(12.dp)) {
                    Row(modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween) {
                        Text(j.job_id, style = MaterialTheme.typography.titleSmall)
                        Text(j.status.uppercase(Locale.US),
                            color = statusColor(j.status),
                            style = MaterialTheme.typography.labelLarge)
                    }
                    Text(stageSummary(j), style = MaterialTheme.typography.bodySmall)
                    j.progress?.let { p ->
                        if (p.stage.isNotBlank() &&
                            j.status in setOf("transcribing", "cleaning",
                                              "extracting", "drafting",
                                              "delivering")) {
                            val el = p.elapsed_s
                            val elTxt = if (el >= 60) "${el / 60}m${"%02d".format(el % 60)}s"
                                        else "${el}s"
                            Text("in progress: ${p.stage} - " +
                                    (if (p.pct_approx > 0) "~${p.pct_approx}% "
                                     else "") + "(elapsed $elTxt)",
                                color = Color(0xFFB26A00),
                                style = MaterialTheme.typography.bodySmall)
                            if (p.pct_approx > 0)
                                LinearProgressIndicator(
                                    progress = { p.pct_approx / 100f },
                                    modifier = Modifier.fillMaxWidth().padding(top = 4.dp))
                        }
                    }
                    j.error?.let { Text(it, color = Color(0xFFB00020),
                                        style = MaterialTheme.typography.bodySmall) }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        if (j.has_docx && server != null) {
                            TextButton(onClick = {
                                ctx.startActivity(Intent(
                                    Intent.ACTION_VIEW,
                                    Uri.parse(ApiClient(server!!).docxUrl(j.job_id))))
                            }) { Text("Open memo") }
                        }
                        if ((j.status == "sent" || j.status == "failed") && server != null) {
                            TextButton(onClick = {
                                scope.launch {
                                    try {
                                        ApiClient(server!!).rerun(j.job_id)
                                        load()
                                    } catch (e: Exception) {
                                        err = "rerun failed: ${e.message}"
                                    }
                                }
                            }) { Text("Re-run") }
                        }
                    }
                }
            }
        }
        if (jobs.isEmpty() && err == null) item {
            Text("nothing here yet", style = MaterialTheme.typography.bodySmall,
                 modifier = Modifier.padding(top = 24.dp))
        }
    }
}
