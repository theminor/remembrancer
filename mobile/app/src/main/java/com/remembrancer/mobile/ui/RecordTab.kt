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
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardCapitalization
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
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private fun fmtClock(ms: Long): String {
    val t = ms / 1000
    return String.format(Locale.US, "%d:%02d", t / 60, t % 60)
}

private fun fmtSec(s: Double): String =
    String.format(Locale.US, "%d:%02d", s.toLong() / 60, s.toLong() % 60)

fun sendService(ctx: Context, action: String, sid: String? = null,
                client: String? = null, force: Boolean = false,
                speakers: Int = -1) {
    val i = Intent(ctx, RecordService::class.java).setAction(action)
    if (sid != null) i.putExtra(RecordService.EXTRA_SID, sid)
    if (client != null) i.putExtra(RecordService.EXTRA_CLIENT, client)
    if (speakers >= 0) i.putExtra(RecordService.EXTRA_SPEAKERS, speakers)
    if (force) i.putExtra(RecordService.EXTRA_FORCE, true)
    ContextCompat.startForegroundService(ctx, i)
}

@Composable
fun RecordTab(nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val snap by RecordStateFlow.snapshot.collectAsState()
    val settings = remember { SettingsStore(ctx) }
    val appSettings by settings.flow.collectAsState(initial = null)
    // saveable: the client name survives screen-off, tab switches, and even
    // process recreation (John: it kept vanishing with plain remember)
    var client by rememberSaveable { mutableStateOf("") }
    // per-recording speaker count for diarization; 0 = auto (not sent).
    // rememberSaveable like `client`: survives screen-off and process death.
    var speakers by rememberSaveable { mutableStateOf(0) }
    var pending by remember { mutableStateOf(listOf<SessionRecord>()) }
    var sentToday by remember { mutableStateOf(listOf<SessionRecord>()) }
    var editorRec by remember { mutableStateOf<SessionRecord?>(null) }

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

    // live mirror of the in-progress session: segments close on pause and
    // markers arrive on the fly, so poll while a recording is open
    LaunchedEffect(snap.sid, snap.state) {
        val id = snap.sid
        if (id == null) { editorRec = null; return@LaunchedEffect }
        while (true) {
            editorRec = SessionsStore.get(id) ?: break
            kotlinx.coroutines.delay(700)
        }
    }

    fun begin(c: String) {
        sendService(ctx, RecordService.ACTION_START, client = c.trim(),
                    speakers = speakers)
        scope.launch { settings.rememberClient(c.trim()) }  // feeds the chips
    }

    val micLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) begin(client)
    }

    Column(modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
        .padding(20.dp)) {

        OutlinedTextField(
            value = client, onValueChange = { client = it },
            label = { Text("Client / matter (optional)") },
            keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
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
        // Per-recording speaker count (rides with THIS recording via the
        // session record -> upload manifest -> watcher sidecar). Tappable
        // mid-recording too: change your mind about the roster, the upload
        // picks up the latest value. 0 = auto (server decides).
        Row(modifier = Modifier.horizontalScroll(rememberScrollState())
            .padding(top = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text("Speakers:", style = MaterialTheme.typography.labelLarge)
            // guidance: known headcount -> tap the number (beats auto at 3+
            // voices; auto merges similar timbres); unknown/small -> Auto.
            listOf(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12).forEach { n ->
                AssistChip(
                    onClick = {
                        speakers = n
                        val live = snap.sid ?: snap.lastSid
                        if (live != null) SessionsStore.update(live) {
                            s -> s.copy(numSpeakers = n)
                        }
                    },
                    label = { Text(if (n == 0) "Auto" else "$n") },
                    leadingIcon = { if (speakers == n) Text("✓") },
                )
            }
        }

        Spacer(Modifier.height(24.dp))

        if (snap.state == "idle") {
            Button(onClick = {
                val ok = ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) ==
                        PackageManager.PERMISSION_GRANTED
                if (ok) begin(client)
                else micLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }, modifier = Modifier.fillMaxWidth().height(144.dp)) {
                Text("Record", style = MaterialTheme.typography.headlineMedium)
            }
        } else {
            // small row: Stop is decisive but rare; big button is the
            // meeting's most-used control (Pause/Resume), John's design call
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
            }, modifier = Modifier.fillMaxWidth().height(144.dp)) {
                Text(if (snap.state == "recording") "Pause" else "Resume",
                     style = MaterialTheme.typography.headlineMedium)
            }
            if (snap.state == "paused") Text(
                "paused - Resume continues recording; prune segments below",
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.padding(top = 8.dp))

            // live segment + marker editor (visible while paused AND while
            // recording: closed segments are always prunable; deletions take
            // effect when the recording is sent)
            editorRec?.let { er ->
                Card(modifier = Modifier.fillMaxWidth().padding(top = 16.dp)) {
                    Column(Modifier.padding(12.dp)) {
                        Text("Segments so far: ${er.segments.size} " +
                             "(${fmtSec(er.activeSec())})",
                             style = MaterialTheme.typography.titleSmall)
                        if (er.segments.isEmpty())
                            Text("first segment still open...",
                                 style = MaterialTheme.typography.bodySmall)
                        er.segments.forEach { seg ->
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(seg.name.removePrefix("seg")
                                        .removeSuffix(".m4a") +
                                     " - " + fmtSec(seg.durationSec),
                                     style = MaterialTheme.typography.bodyMedium,
                                     modifier = Modifier.weight(1f))
                                if (!seg.kept) Text("deleted",
                                    color = Color(0xFFB00020),
                                    style = MaterialTheme.typography.bodySmall,
                                    modifier = Modifier.padding(end = 6.dp))
                                Checkbox(checked = seg.kept, onCheckedChange = { on ->
                                    SessionsStore.update(er.id) { s ->
                                        s.copy(segments = s.segments.map {
                                            if (it.name == seg.name)
                                                it.copy(kept = on) else it
                                        })
                                    }
                                })
                            }
                        }
                        if (er.markers.isNotEmpty()) {
                            Text("Markers",
                                 style = MaterialTheme.typography.titleSmall,
                                 modifier = Modifier.padding(top = 6.dp))
                            er.markers.forEachIndexed { idx, m ->
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text("#" + fmtSec(m),
                                         style = MaterialTheme.typography.bodyMedium,
                                         modifier = Modifier.weight(1f))
                                    TextButton(onClick = {
                                        SessionsStore.update(er.id) { s ->
                                            s.copy(markers = s.markers
                                                .filterIndexed { j, _ -> j != idx })
                                        }
                                    }) { Text("remove", color = Color(0xFFB00020)) }
                                }
                            }
                        }
                        Text("Unchecked segments are dropped when this is sent.",
                             style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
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
                    if (cur.state != SessionRecord.QUEUED) break
                    kotlinx.coroutines.delay(400)
                }
                nowT = System.currentTimeMillis()
                val cur = SessionsStore.get(lastSid)
                if (cur?.state == SessionRecord.UPLOADED)
                    MainActivity.tabTarget.value = "jobs"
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
                        Text(last.client.ifBlank { last.id },
                             style = MaterialTheme.typography.titleMedium)
                        when (last.state) {
                            SessionRecord.QUEUED -> {
                                if (remaining > 0) {
                                    Text("Sending in ${remaining}s - " +
                                         "Cancel holds it until you send",
                                         style = MaterialTheme.typography.bodyMedium)
                                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                                        modifier = Modifier.padding(top = 8.dp)) {
                                        // skip the rest of the countdown (A, 12-08):
                                        // re-enqueues the upload with zero delay
                                        Button(onClick = {
                                            sendService(ctx,
                                                RecordService.ACTION_SEND_NOW, lastSid)
                                            MainActivity.tabTarget.value = "jobs"
                                        }) { Text("Send now") }
                                        OutlinedButton(onClick = {
                                            sendService(ctx,
                                                RecordService.ACTION_CANCEL_AUTO, lastSid)
                                            MainActivity.tabTarget.value = "jobs"
                                        }) { Text("Cancel") }
                                        OutlinedButton(onClick = {
                                            MainActivity.reviewedSid.value = lastSid
                                            nav.navigate("review")
                                        }) { Text("Review") }
                                        OutlinedButton(onClick = {
                                            sendService(ctx,
                                                RecordService.ACTION_RESUME_SESSION,
                                                lastSid)
                                        }) { Text("Resume") }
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
                                Text("Saved - held, not sent",
                                     style = MaterialTheme.typography.bodyMedium)
                                Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                                    modifier = Modifier.padding(top = 8.dp)) {
                                    Button(onClick = {
                                        sendService(ctx, RecordService.ACTION_SEND_NOW,
                                            lastSid)
                                        MainActivity.tabTarget.value = "jobs"
                                    }) { Text("Send") }
                                    if (appSettings?.wifiOnly == true) {
                                        OutlinedButton(onClick = {
                                            sendService(ctx,
                                                RecordService.ACTION_SEND_NOW, lastSid,
                                                force = true)
                                            MainActivity.tabTarget.value = "jobs"
                                        }) { Text("Send any net") }
                                    }
                                    OutlinedButton(onClick = {
                                        MainActivity.reviewedSid.value = lastSid
                                        nav.navigate("review")
                                    }) { Text("Review") }
                                    OutlinedButton(onClick = {
                                        sendService(ctx,
                                            RecordService.ACTION_RESUME_SESSION, lastSid)
                                    }) { Text("Resume") }
                                }
                            }
                            SessionRecord.FAILED -> {
                                Text("Upload failed: ${last.lastError}",
                                     color = Color(0xFFB00020),
                                     style = MaterialTheme.typography.bodySmall)
                                Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                                    modifier = Modifier.padding(top = 8.dp)) {
                                    Button(onClick = {
                                        sendService(ctx, RecordService.ACTION_SEND_NOW,
                                            lastSid)
                                    }) { Text("Retry") }
                                    OutlinedButton(onClick = {
                                        sendService(ctx,
                                            RecordService.ACTION_RESUME_SESSION, lastSid)
                                    }) { Text("Resume") }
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
                        MainActivity.reviewedSid.value = s.id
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
                            SessionRecord.QUEUED -> Text(
                                if (appSettings?.wifiOnly == true)
                                    "queued for upload (Wi-Fi only is ON)"
                                else "queued for sending...",
                                color = Color(0xFFB26A00))
                            SessionRecord.FAILED -> Text("failed: ${s.lastError}",
                                color = Color(0xFFB00020),
                                style = MaterialTheme.typography.bodySmall)
                            SessionRecord.AWAITING -> Text("held - waiting for you to send",
                                style = MaterialTheme.typography.bodySmall)
                        }
                        // direct actions so review is never the only door
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp),
                            modifier = Modifier.padding(top = 4.dp)) {
                            if (s.state == SessionRecord.QUEUED) {
                                OutlinedButton(onClick = {
                                    sendService(ctx, RecordService.ACTION_CANCEL_AUTO,
                                        s.id)
                                }) { Text("Hold") }
                            }
                            if (s.state != SessionRecord.QUEUED) {
                                Button(onClick = {
                                    sendService(ctx, RecordService.ACTION_SEND_NOW, s.id)
                                    MainActivity.tabTarget.value = "jobs"
                                }) { Text("Send") }
                                if (appSettings?.wifiOnly == true) {
                                    OutlinedButton(onClick = {
                                        sendService(ctx, RecordService.ACTION_SEND_NOW,
                                            s.id, force = true)
                                        MainActivity.tabTarget.value = "jobs"
                                    }) { Text("Send any net") }
                                }
                            }
                            OutlinedButton(onClick = {
                                sendService(ctx, RecordService.ACTION_RESUME_SESSION, s.id)
                            }) { Text("Resume") }
                            OutlinedButton(onClick = {
                                MainActivity.reviewedSid.value = s.id
                                nav.navigate("review")
                            }) { Text("Review") }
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
