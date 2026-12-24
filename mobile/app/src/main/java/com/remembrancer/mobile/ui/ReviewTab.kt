package com.remembrancer.mobile.ui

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
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import com.remembrancer.mobile.MainActivity
import com.remembrancer.mobile.SessionRecord
import com.remembrancer.mobile.SessionsStore
import com.remembrancer.mobile.record.RecordService
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private fun fmtSec(s: Double): String =
    String.format(Locale.US, "%d:%02d", s.toLong() / 60, s.toLong() % 60)

@Composable
fun ReviewTab(sid: String, nav: NavHostController) {
    val ctx = LocalContext.current
    var rec by remember { mutableStateOf(SessionsStore.get(sid)) }
    var confirmDiscard by remember { mutableStateOf(false) }
    val player = remember { mutableStateOf<android.media.MediaPlayer?>(null) }
    var playingName by remember { mutableStateOf<String?>(null) }

    DisposableEffect(Unit) { onDispose { player.value?.release() } }

    fun refresh() { rec = SessionsStore.get(sid) }

    val r = rec
    if (r == null) {
        Text("Session not found", modifier = Modifier.padding(24.dp))
        return
    }
    val editable = r.state == SessionRecord.AWAITING || r.state == SessionRecord.FAILED

    Column(modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
        .padding(20.dp)) {

        Text(SimpleDateFormat("EEEE, MMMM d 'at' HH:mm", Locale.US)
            .format(Date(r.startedAtMs)),
            style = MaterialTheme.typography.titleMedium)
        Text("${r.segments.size} segments - ${fmtSec(r.activeSec())} of audio",
            style = MaterialTheme.typography.bodySmall)
        r.lastError?.let { Text(it, color = Color(0xFFB00020),
                                 style = MaterialTheme.typography.bodySmall) }

        Spacer(Modifier.height(12.dp))
        OutlinedTextField(
            value = r.client,
            onValueChange = { v ->
                SessionsStore.update(sid) { it.copy(client = v) }
                refresh()
            },
            label = { Text("Client / matter") },
            keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )

        if (r.markers.isNotEmpty()) {
            Spacer(Modifier.height(10.dp))
            Text("Markers", style = MaterialTheme.typography.titleSmall)
            Row(modifier = Modifier.horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                r.markers.sorted().forEach { Text("#" + fmtSec(it),
                    style = MaterialTheme.typography.bodyMedium) }
            }
        }

        Spacer(Modifier.height(14.dp))
        Text("Segments", style = MaterialTheme.typography.titleSmall)
        val dir = SessionsStore.segmentsDir(sid)
        r.segments.forEachIndexed { i, seg ->
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                Text("%03d".format(i), style = MaterialTheme.typography.bodySmall,
                     modifier = Modifier.padding(end = 8.dp))
                Text(fmtSec(seg.durationSec), modifier = Modifier.padding(end = 8.dp))
                OutlinedButton(onClick = {
                    val f = java.io.File(dir, seg.name)
                    if (playingName == seg.name) {
                        player.value?.release(); player.value = null
                        playingName = null
                    } else {
                        player.value?.release()
                        player.value = android.media.MediaPlayer.create(
                            ctx, androidx.core.content.FileProvider.getUriForFile(
                                ctx, ctx.packageName + ".fileprovider", f)
                        )?.apply { start() }
                        playingName = seg.name
                    }
                }) { Text(if (playingName == seg.name) "Stop" else "Play") }
                if (editable) {
                    Checkbox(checked = seg.kept, onCheckedChange = { on ->
                        SessionsStore.update(sid) { s ->
                            s.copy(segments = s.segments.map {
                                if (it.name == seg.name) it.copy(kept = on) else it
                            })
                        }
                        refresh()
                    })
                    if (!seg.kept) Text("deleted", color = Color(0xFFB00020),
                                        style = MaterialTheme.typography.bodySmall)
                }
            }
        }

        Spacer(Modifier.height(18.dp))
        val wifi = remember { com.remembrancer.mobile.SettingsStore(ctx) }
            .flow.collectAsState(initial = null).value?.wifiOnly ?: false
        when (r.state) {
            SessionRecord.AWAITING, SessionRecord.FAILED -> Row(
                horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Button(onClick = {
                    sendService(ctx, RecordService.ACTION_SEND_NOW, sid)
                    MainActivity.tabTarget.value = "jobs"
                }) { Text("Send") }
                if (wifi) {
                    OutlinedButton(onClick = {
                        sendService(ctx, RecordService.ACTION_SEND_NOW, sid,
                            force = true)
                        MainActivity.tabTarget.value = "jobs"
                    }) { Text("Any net") }
                }
                OutlinedButton(onClick = {
                    sendService(ctx, RecordService.ACTION_RESUME_SESSION, sid)
                    nav.popBackStack("record", inclusive = false)
                }) { Text("Resume") }
                OutlinedButton(onClick = { confirmDiscard = true }) { Text("Discard") }
            }
            SessionRecord.QUEUED -> Column {
                Text("Queued for upload. Cancel holds it; Resume reopens " +
                     "the recorder at the end of this session.")
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                    modifier = Modifier.padding(top = 8.dp)) {
                    OutlinedButton(onClick = {
                        sendService(ctx, RecordService.ACTION_CANCEL_AUTO, sid)
                        refresh()
                    }) { Text("Cancel auto-send") }
                    Button(onClick = {
                        sendService(ctx, RecordService.ACTION_SEND_NOW, sid)
                        MainActivity.tabTarget.value = "jobs"
                    }) { Text("Send now") }
                    OutlinedButton(onClick = {
                        sendService(ctx, RecordService.ACTION_RESUME_SESSION, sid)
                        nav.popBackStack("record", inclusive = false)
                    }) { Text("Resume") }
                }
            }
            SessionRecord.UPLOADED -> Text(
                "Uploaded. Follow it in the Jobs tab${
                    r.jobId?.let { ": $it" } ?: ""}")
        }

        Spacer(Modifier.height(24.dp))
        TextButton(onClick = { nav.popBackStack() }) { Text("Back") }
    }

    if (confirmDiscard) {
        AlertDialog(onDismissRequest = { confirmDiscard = false },
            title = { Text("Discard this recording?") },
            text = { Text("Audio for this session is deleted from the phone and never sent.") },
            confirmButton = {
                TextButton(onClick = {
                    SessionsStore.update(sid) {
                        it.copy(state = SessionRecord.DISCARDED)
                    }
                    SessionsStore.segmentsDir(sid).deleteRecursively()
                    nav.popBackStack()
                }) { Text("Discard", color = Color(0xFFB00020)) }
            },
            dismissButton = {
                TextButton(onClick = { confirmDiscard = false }) { Text("Keep") }
            })
    }
}
