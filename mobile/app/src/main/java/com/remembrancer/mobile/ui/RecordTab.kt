package com.remembrancer.mobile.ui

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.SystemClock
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.navigation.NavHostController
import com.remembrancer.mobile.MainActivity
import com.remembrancer.mobile.SessionRecord
import com.remembrancer.mobile.SessionsStore
import com.remembrancer.mobile.SettingsStore
import com.remembrancer.mobile.record.RecordService
import com.remembrancer.mobile.record.RecordStateFlow
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private fun fmtClock(ms: Long): String {
    val t = ms / 1000
    return String.format(Locale.US, "%d:%02d", t / 60, t % 60)
}

fun sendService(ctx: Context, action: String, sid: String? = null,
                client: String? = null) {
    val i = Intent(ctx, RecordService::class.java).setAction(action)
    if (sid != null) i.putExtra(RecordService.EXTRA_SID, sid)
    if (client != null) i.putExtra(RecordService.EXTRA_CLIENT, client)
    ContextCompat.startForegroundService(ctx, i)
}

@Composable
fun RecordTab(nav: NavHostController) {
    val ctx = LocalContext.current
    val snap by RecordStateFlow.snapshot.collectAsState()
    val settings = remember { SettingsStore(ctx) }
    val appSettings by settings.flow.collectAsState(initial = null)
    var client by remember { mutableStateOf("") }
    var pending by remember { mutableStateOf(listOf<SessionRecord>()) }
    var sentToday by remember { mutableStateOf(listOf<SessionRecord>()) }

    LaunchedEffect(snap.state, snap.sid, snap.lastSid, snap.graceUntilMs) {
        pending = SessionsStore.load()
            .filter { it.state == SessionRecord.AWAITING ||
                      it.state == SessionRecord.FAILED ||
                      it.state == SessionRecord.QUEUED }
            .sortedByDescending { it.startedAtMs }
        val cutoff = System.currentTimeMillis() - 24 * 3600_000L
        sentToday = SessionsStore.load()
            .filter { it.state == SessionRecord.UPLOADED &&
                      (it.uploadedAtMs ?: 0) > cutoff }
            .sortedByDescending { it.uploadedAtMs }
    }

    val micLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) sendService(ctx, RecordService.ACTION_START, client = client.trim())
    }

    Column(modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
        .padding(20.dp)) {

        OutlinedTextField(
            value = client, onValueChange = { client = it },
            label = { Text("Client / matter (optional)") },
            enabled = snap.state == "idle",
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        val hist = appSettings?.clientHistory ?: emptyList()
        if (snap.state == "idle" && hist.isNotEmpty()) {
            Row(modifier = Modifier.horizontalScroll(rememberScrollState())
                .padding(top = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                hist.take(5).forEach { h ->
                    AssistChip(onClick = { client = h }, label = { Text(h) })
                }
            }
        }

        Spacer(Modifier.height(24.dp))

        if (snap.state == "idle") {
            Button(onClick = {
                val ok = ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) ==
                        PackageManager.PERMISSION_GRANTED
                if (ok) sendService(ctx, RecordService.ACTION_START, client = client.trim())
                else micLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }, modifier = Modifier.fillMaxWidth().height(72.dp)) {
                Text("Record", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            // small row first: Stop is the other big decision but not the
            // frequent one; Marker stays handy. Big button = Pause/Resume,
            // the most-used control during a meeting (John's design call).
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                modifier = Modifier.fillMaxWidth()) {
                OutlinedButton(onClick = { sendService(ctx, RecordService.ACTION_STOP) },
                    modifier = Modifier.weight(1f)) {
                    Text("Stop")
                }
                OutlinedButton(onClick = { sendService(ctx, RecordService.ACTION_MARKER) },
                    modifier = Modifier.weight(1f)) {
                    Text("Marker")
                }
            }
            Spacer(Modifier.height(12.dp))
            LiveTimer(snap.state)
            Spacer(Modifier.height(12.dp))
            Button(onClick = {
                sendService(ctx, if (snap.state == "recording")
                    RecordService.ACTION_PAUSE else RecordService.ACTION_RESUME)
            }, modifier = Modifier.fillMaxWidth().height(72.dp)) {
                Text(if (snap.state == "recording") "Pause" else "Resume",
                     style = MaterialTheme.typography.headlineSmall)
            }
            if (snap.state == "paused") Text(
                "paused - resume to continue recording",
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.padding(top = 8.dp))
        }

        // grace window right on the main screen, not just a notification
        if (snap.state == "idle" && snap.lastSid != null) {
            val lastSid = snap.lastSid!!
            var nowT by remember(snap.graceUntilMs, lastSid) {
                mutableStateOf(System.currentTimeMillis())
            }
            // ticks through the grace countdown AND the upload itself
            LaunchedEffect(snap.graceUntilMs, lastSid) {
                while (true) {
                    nowT = System.currentTimeMillis()
                    val cur = SessionsStore.get(lastSid) ?: break
                    val graceDone = nowT >= snap.graceUntilMs
                    if (graceDone && cur.state != SessionRecord.QUEUED) break
                    kotlinx.coroutines.delay(400)
                }
                nowT = System.currentTimeMillis()
            }
            val last = remember(nowT, snap.graceUntilMs, snap.lastSid) {
                SessionsStore.get(lastSid)
            }
            if (last != null && last.state != SessionRecord.UPLOADED) {
                val remaining = ((snap.graceUntilMs - nowT + 999) / 1000).toInt()
                Card(modifier = Modifier.fillMaxWidth().padding(top = 20.dp),
                    border = androidx.compose.foundation.BorderStroke(
                        2.dp, MaterialTheme.colorScheme.primary)) {
                    Column(Modifier.padding(14.dp)) {
                        when (last.state) {
                            SessionRecord.QUEUED -> {
                                if (remaining > 0) {
                                    Text("Sending in ${remaining}s",
                                         style = MaterialTheme.typography.titleMedium)
                                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                                        modifier = Modifier.padding(top = 8.dp)) {
                                        OutlinedButton(onClick = {
                                            sendService(ctx, RecordService.ACTION_CANCEL_AUTO,
                                                lastSid)
                                        }) { Text("Cancel auto-send") }
                                        Button(onClick = {
                                            MainActivity.reviewedSid.value = lastSid
                                            nav.navigate("review")
                                        }) { Text("Review") }
                                    }
                                } else {
                                    val pct = last.uploadPct
                                    Text(when {
                                        pct != null && pct in 1..99 ->
                                            "Uploading... ${pct}%"
                                        nowT > snap.graceUntilMs + 12_000 ->
                                            "Queued - waiting for Wi-Fi?"
                                        else -> "Sending now..."
                                    }, style = MaterialTheme.typography.titleMedium)
                                    if (pct != null && pct in 1..99)
                                        LinearProgressIndicator(
                                            progress = { pct / 100f },
                                            modifier = Modifier.fillMaxWidth()
                                                .padding(top = 8.dp))
                                }
                            }
                            SessionRecord.AWAITING -> {
                                Text("Saved - not sent",
                                     style = MaterialTheme.typography.titleMedium)
                                Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                                    modifier = Modifier.padding(top = 8.dp)) {
                                    Button(onClick = {
                                        sendService(ctx, RecordService.ACTION_SEND_NOW, lastSid)
                                    }) { Text("Send now") }
                                    OutlinedButton(onClick = {
                                        MainActivity.reviewedSid.value = lastSid
                                        nav.navigate("review")
                                    }) { Text("Review") }
                                }
                            }
                            SessionRecord.FAILED -> {
                                Text("Upload failed: ${last.lastError}",
                                     color = Color(0xFFB00020),
                                     style = MaterialTheme.typography.titleSmall)
                                Button(onClick = {
                                    sendService(ctx, RecordService.ACTION_SEND_NOW, lastSid)
                                }, modifier = Modifier.padding(top = 8.dp)) {
                                    Text("Retry now")
                                }
                            }
                        }
                    }
                }
            } else if (last?.state == SessionRecord.UPLOADED) {
                Text("Uploaded - follow it in the Jobs tab",
                     color = Color(0xFF1B7F3B),
                     style = MaterialTheme.typography.bodyMedium,
                     modifier = Modifier.padding(top = 16.dp))
            }
        }

        if (sentToday.isNotEmpty()) {
            Spacer(Modifier.height(20.dp))
            Text("Sent in the last 24 hours", style = MaterialTheme.typography.titleMedium)
            Spacer(Modifier.height(8.dp))
            sentToday.forEach { s ->
                Card(modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                    Column(Modifier.padding(10.dp)) {
                        Text(s.client.ifBlank { s.id },
                             style = MaterialTheme.typography.titleSmall)
                        Text("uploaded - follow it in the Jobs tab",
                             color = Color(0xFF1B7F3B),
                             style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }

        if (pending.isNotEmpty()) {
            Spacer(Modifier.height(28.dp))
            Text("Not sent yet", style = MaterialTheme.typography.titleMedium)
            Spacer(Modifier.height(8.dp))
            pending.forEach { s ->
                Card(modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)
                    .clickable {
                        com.remembrancer.mobile.MainActivity.reviewedSid.value = s.id
                        nav.navigate("review")
                    }) {
                    Column(Modifier.padding(12.dp)) {
                        Text(s.client.ifBlank { s.id },
                             style = MaterialTheme.typography.titleSmall)
                        Text(SimpleDateFormat("MMM d, HH:mm", Locale.US)
                            .format(Date(s.startedAtMs)) +
                            " - ${s.segments.size} seg - " +
                            fmtClock((s.activeSec() * 1000).toLong()),
                            style = MaterialTheme.typography.bodySmall)
                        when (s.state) {
                            SessionRecord.QUEUED -> Text("queued for sending...",
                                color = Color(0xFFB26A00))
                            SessionRecord.FAILED -> Text("failed: ${s.lastError}",
                                color = Color(0xFFB00020),
                                style = MaterialTheme.typography.bodySmall)
                            SessionRecord.AWAITING -> Text("waiting for you to send",
                                style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun LiveTimer(state: String) {
    var now by remember { mutableStateOf(SystemClock.elapsedRealtime()) }
    LaunchedEffect(state) {
        while (state == "recording") {
            now = SystemClock.elapsedRealtime()
            kotlinx.coroutines.delay(500)
        }
    }
    val snap = RecordStateFlow.snapshot.value
    Text(
        text = fmtClock(snap.activeMs(now)) +
                if (state == "paused") "  (paused)" else "",
        style = MaterialTheme.typography.displayMedium,
        textAlign = TextAlign.Center,
        modifier = Modifier.fillMaxWidth(),
    )
}
