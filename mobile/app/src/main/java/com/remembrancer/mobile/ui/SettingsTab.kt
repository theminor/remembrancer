package com.remembrancer.mobile.ui

import android.content.Intent
import android.net.Uri
import android.provider.Settings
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
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.remembrancer.mobile.BuildConfig
import com.remembrancer.mobile.SettingsStore
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

@Composable
fun SettingsTab() {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val settings = remember { SettingsStore(ctx) }
    val s by settings.flow.collectAsState(initial = null)
    val cfg = s ?: return

    var url by remember(cfg.serverUrl) { mutableStateOf(cfg.serverUrl) }
    var grace by remember(cfg.autoSendDelaySec) {
        mutableStateOf(cfg.autoSendDelaySec / 90f)
    }
    var keep by remember(cfg.keepDays) { mutableStateOf(cfg.keepDays.toFloat()) }

    Column(modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
        .padding(20.dp)) {

        Text("Server", style = MaterialTheme.typography.titleMedium)
        OutlinedTextField(value = url, onValueChange = { url = it },
            singleLine = true, modifier = Modifier.fillMaxWidth(),
            label = { Text("API base URL (your tailnet address)") })
        Button(onClick = { scope.launch { settings.setServer(url) } },
            modifier = Modifier.padding(top = 6.dp)) { Text("Save server") }

        Spacer(Modifier.height(24.dp))
        Row(verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
            modifier = Modifier.fillMaxWidth()) {
            Text("Auto-send after Stop", modifier = Modifier.weight(1f))
            Switch(checked = cfg.autoSend,
                onCheckedChange = { v -> scope.launch { settings.setAutoSend(v) } })
        }
        if (cfg.autoSend) {
            Text("Send after: ${cfg.autoSendDelaySec} s  (0 = immediate)")
            Slider(value = grace, onValueChange = { grace = it },
                valueRange = 0f..1f,
                onValueChangeFinished = {
                    scope.launch { settings.setGrace((grace * 90).roundToInt()) }
                })
        }

        Spacer(Modifier.height(16.dp))
        Row(verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
            modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.weight(1f)) {
                Text("Upload on Wi-Fi only")
                Text("Holds uploads for an unmetered network; " +
                     "\"Send now\" always overrides.",
                     style = MaterialTheme.typography.bodySmall)
            }
            Switch(checked = cfg.wifiOnly,
                onCheckedChange = { v -> scope.launch { settings.setWifiOnly(v) } })
        }

        Spacer(Modifier.height(16.dp))
        Text("Keep audio on phone: ${cfg.keepDays} days after sending  (0 = delete right away)")
        Slider(value = keep, onValueChange = { keep = it },
            valueRange = 0f..30f, steps = 29,
            onValueChangeFinished = {
                scope.launch { settings.setKeepDays(keep.roundToInt()) }
            })

        Spacer(Modifier.height(24.dp))
        Text("Server settings", style = MaterialTheme.typography.titleMedium)
        Text("stored on the server, edited from here",
             style = MaterialTheme.typography.bodySmall)
        var srv by remember(cfg.serverUrl) { mutableStateOf<String?>(null) }
        var recip by remember { mutableStateOf("") }
        var failRecip by remember { mutableStateOf("") }
        var sender by remember { mutableStateOf("") }
        var delAudio by remember { mutableStateOf(false) }
        var doDiarize by remember { mutableStateOf(true) }
        var nSpeakers by remember { mutableStateOf(0f) }
        var hotw by remember { mutableStateOf("") }
        var retDays by remember { mutableStateOf(30f) }
        var llmModel by remember { mutableStateOf("") }
        var asrModel by remember { mutableStateOf("default") }
        var models by remember {
            mutableStateOf<com.remembrancer.mobile.net.ModelList?>(null)
        }
        var srvErr by remember { mutableStateOf<String?>(null) }
        LaunchedEffect(cfg.serverUrl) {
            try {
                val ss = com.remembrancer.mobile.net.ApiClient(cfg.serverUrl)
                    .getServerSettings()
                recip = ss.delivery.email_to.joinToString(", ")
                failRecip = ss.delivery.failure_email_to.joinToString(", ")
                sender = ss.delivery.sender_name ?: "John's AI"
                delAudio = ss.watch.delete_after_process ?: true
                doDiarize = ss.asr.diarize ?: true
                nSpeakers = (ss.asr.num_speakers ?: 0).toFloat()
                hotw = ss.watch.hotwords ?: ""
                retDays = (ss.paths.audio_retention_days ?: 30).toFloat()
                llmModel = ss.providers.default.model ?: ""
                asrModel = ss.asr.model ?: "default"
                srv = "loaded"
                srvErr = null
            } catch (e: Exception) {
                srvErr = "could not load: ${e.message}"
                srv = "error"
            }
            try {
                models = com.remembrancer.mobile.net.ApiClient(cfg.serverUrl)
                    .getModels()
            } catch (e: Exception) {
                models = null   // pickers fall back to current values only
            }
        }
        when (srv) {
            null -> Text("loading...", style = MaterialTheme.typography.bodySmall)
            "error" -> Text(srvErr ?: "server unreachable",
                color = Color(0xFFB00020),
                style = MaterialTheme.typography.bodySmall)
            else -> Column {
                OutlinedTextField(recip, { recip = it },
                    label = { Text("Memo recipients (comma-separated)") },
                    modifier = Modifier.fillMaxWidth())
                // known addresses: tap to add/remove (recipient on/off = one tap
                // once the address has been saved once)
                val addrHist = cfg.addrHistory
                if (addrHist.isNotEmpty()) {
                    Row(modifier = Modifier.horizontalScroll(rememberScrollState())
                        .padding(top = 4.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        addrHist.forEach { a ->
                            val on = recip.split(',').map { it.trim() }
                                .any { it.equals(a, ignoreCase = true) }
                            AssistChip(
                                onClick = {
                                    val cur = recip.split(',', '\n')
                                        .map { it.trim() }.filter { it.isNotEmpty() }
                                        .toMutableList()
                                    if (on) cur.removeAll { it.equals(a, true) }
                                    else cur.add(a)
                                    recip = cur.joinToString(", ")
                                },
                                label = { Text(a.substringBefore('@')) },
                                leadingIcon = {
                                    Text(if (on) "✓" else "+")
                                },
                            )
                        }
                    }
                }
                OutlinedTextField(sender, { sender = it }, singleLine = true,
                    label = { Text("Sender name on memos") },
                    modifier = Modifier.fillMaxWidth()
                        .padding(top = 8.dp))
                // failures are ops traffic: separate list (empty = same as
                // memo recipients)
                OutlinedTextField(failRecip, { failRecip = it },
                    label = {
                        Text("Failure-only recipients (empty = same as above)")
                    },
                    modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
                if (cfg.addrHistory.isNotEmpty()) {
                    Row(modifier = Modifier.horizontalScroll(rememberScrollState())
                        .padding(top = 4.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        cfg.addrHistory.forEach { a ->
                            val on = failRecip.split(',').map { it.trim() }
                                .any { it.equals(a, ignoreCase = true) }
                            AssistChip(
                                onClick = {
                                    val cur = failRecip.split(',', '\n')
                                        .map { it.trim() }.filter { it.isNotEmpty() }
                                        .toMutableList()
                                    if (on) cur.removeAll { it.equals(a, true) }
                                    else cur.add(a)
                                    failRecip = cur.joinToString(", ")
                                },
                                label = { Text("fail: " + a.substringBefore('@')) },
                                leadingIcon = { Text(if (on) "✓" else "+") },
                            )
                        }
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) {
                    Text("Delete audio on server after memo",
                         modifier = Modifier.weight(1f))
                    Switch(checked = delAudio, onCheckedChange = { delAudio = it })
                }
                Row(verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text("Speaker labels (diarization)")
                        Text("off = faster; transcript without names",
                             style = MaterialTheme.typography.bodySmall)
                    }
                    Switch(checked = doDiarize, onCheckedChange = { doDiarize = it })
                }
                // Speaker-count slider: 0 = auto-detect (server default);
                // 1 = assert a single voice (service skips the diarizer);
                // 2+ = roster-constrained, exact count. Only meaningful when
                // diarization is on; drag to 1 for a known monologue.
                if (doDiarize) {
                    val ns = nSpeakers.roundToInt()
                    Text(when (ns) {
                        0 -> "Speakers: auto-detect"
                        1 -> "Speakers: 1 (one voice \u2014 labels skipped)"
                        else -> "Speakers: exactly $ns"
                    }, modifier = Modifier.padding(top = 6.dp))
                    Slider(value = nSpeakers,
                        onValueChange = { nSpeakers = it },
                        valueRange = 0f..8f, steps = 7)
                }
                OutlinedTextField(hotw, { hotw = it },
                    label = { Text("Global hotwords (comma-separated)") },
                    modifier = Modifier.fillMaxWidth().padding(top = 8.dp))

                // --- model pickers (live lists from the services) --------
                val asrChoices = (models?.asr ?: emptyList()) +
                    listOf(asrModel).filter { it.isNotBlank() }
                        .filter { it !in (models?.asr ?: emptyList()) }
                if (asrChoices.isNotEmpty()) {
                    Text("Transcription model (voice->text)",
                         modifier = Modifier.padding(top = 10.dp))
                    Text("large-v3 = best accuracy, slowest; turbo ~3x " +
                         "faster; default = server's pinned model",
                         style = MaterialTheme.typography.bodySmall)
                    Row(modifier = Modifier.horizontalScroll(rememberScrollState())
                        .padding(top = 4.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        asrChoices.distinct().forEach { m ->
                            AssistChip(onClick = { asrModel = m },
                                label = { Text(m) },
                                leadingIcon = {
                                    if (asrModel == m) Text("✓")
                                })
                        }
                    }
                }
                val llmChoices = (models?.llm ?: emptyList())
                    .filter { !it.startsWith("modelperm") } +
                    listOf(llmModel).filter { it.isNotBlank() }
                        .filter { it !in (models?.llm ?: emptyList()) }
                if (llmChoices.isNotEmpty()) {
                    Text("Summarization model (memo brain)",
                         modifier = Modifier.padding(top = 10.dp))
                    Row(modifier = Modifier.horizontalScroll(rememberScrollState())
                        .padding(top = 4.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        llmChoices.distinct().forEach { m ->
                            AssistChip(onClick = { llmModel = m },
                                label = { Text(m.removePrefix("Qwen").take(28)) },
                                leadingIcon = {
                                    if (llmModel == m) Text("✓")
                                })
                        }
                    }
                    models?.llm_error?.let {
                        Text("llm list unavailable: $it",
                             style = MaterialTheme.typography.bodySmall)
                    }
                }
                Text("Server keeps raw audio: ${retDays.roundToInt()} days",
                     modifier = Modifier.padding(top = 8.dp))
                Slider(value = retDays, onValueChange = { retDays = it },
                    valueRange = 0f..180f, steps = 35)
                srvErr?.let { Text(it, color = Color(0xFFB00020),
                                   style = MaterialTheme.typography.bodySmall) }
                Button(onClick = {
                    val list = recip.split(',', '\n')
                        .map { it.trim() }.filter { it.isNotEmpty() }
                    scope.launch {
                        try {
                            com.remembrancer.mobile.net
                                .ApiClient(cfg.serverUrl)
                                .saveServerSettings(buildMap {
                                    put("delivery.email_to", list)
                                    put("delivery.failure_email_to",
                                        failRecip.split(',', '\n')
                                            .map { it.trim() }
                                            .filter { it.isNotEmpty() })
                                    put("delivery.sender_name", sender.trim())
                                    put("watch.delete_after_process", delAudio)
                                    put("asr.diarize", doDiarize)
                                    put("asr.num_speakers", nSpeakers.roundToInt())
                                    put("watch.hotwords", hotw.trim())
                                    put("paths.audio_retention_days",
                                        retDays.roundToInt())
                                    if (asrModel.isNotBlank())
                                        put("asr.model", asrModel.trim())
                                    if (llmModel.isNotBlank())
                                        put("providers.default.model",
                                            llmModel.trim())
                                })
                            srvErr = null
                            settings.rememberAddresses(list)
                            android.widget.Toast.makeText(
                                ctx, "Saved on server",
                                android.widget.Toast.LENGTH_SHORT).show()
                        } catch (e: Exception) {
                            srvErr = e.message
                        }
                    }
                }, modifier = Modifier.padding(top = 10.dp)) {
                    Text("Save server settings")
                }
                Text("Applies to app uploads and Resilio drops immediately.",
                     style = MaterialTheme.typography.bodySmall)

                // --- test + health -------------------------------------
                var testing by remember { mutableStateOf(false) }
                var testMsg by remember { mutableStateOf<String?>(null) }
                var health by remember {
                    mutableStateOf<com.remembrancer.mobile.net.ServerStatus?>(null)
                }
                var healthErr by remember { mutableStateOf<String?>(null) }
                suspend fun loadHealth() {
                    try {
                        health = com.remembrancer.mobile.net
                            .ApiClient(cfg.serverUrl).getStatus()
                        healthErr = null
                    } catch (e: Exception) {
                        health = null
                        healthErr = e.message
                    }
                }
                LaunchedEffect(cfg.serverUrl) { loadHealth() }
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
                    modifier = Modifier.padding(top = 16.dp)) {
                    OutlinedButton(enabled = !testing, onClick = {
                        testing = true
                        scope.launch {
                            try {
                                com.remembrancer.mobile.net
                                    .ApiClient(cfg.serverUrl).testEmail()
                                testMsg = "Test email sent - check your inbox"
                            } catch (e: Exception) {
                                testMsg = "Failed: ${e.message}"
                            }
                            testing = false
                        }
                    }) { Text(if (testing) "Sending..." else "Send test email") }
                    OutlinedButton(onClick = { scope.launch { loadHealth() } }) {
                        Text("Refresh status")
                    }
                }
                testMsg?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall,
                         color = if (it.startsWith("Test")) Color(0xFF1B7F3B)
                                 else Color(0xFFB00020))
                }
                Text("Server health",
                     style = MaterialTheme.typography.titleSmall,
                     modifier = Modifier.padding(top = 14.dp))
                healthErr?.let {
                    Text("unreachable: $it", color = Color(0xFFB00020),
                         style = MaterialTheme.typography.bodySmall)
                }
                health?.let { h ->
                    @Composable
                    fun line(name: String, ok: Boolean, extra: String = "") =
                        Text("$name: " + if (ok) "OK" else "DOWN" +
                                if (extra.isNotBlank() && !ok) " ($extra)" else "",
                            color = if (ok) Color(0xFF1B7F3B) else Color(0xFFB00020),
                            style = MaterialTheme.typography.bodySmall)
                    line("Transcriber (ASR)", h.asr.ok, h.asr.error ?: "")
                    line("Language model (LLM)", h.llm.ok, h.llm.error ?: "")
                    line("Watcher", h.watch.active && h.watch.folder_exists,
                         if (!h.watch.folder_exists) "folder missing" else "")
                    h.disk_free_gb?.let {
                        Text("Server disk free: $it GB",
                             style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }

        Spacer(Modifier.height(24.dp))
        // live status, not a dead button: Pixel sleep policy is THE thing
        // that silently kills long screen-off recordings
        var checkTick by remember { mutableStateOf(0) }
        val pm = ctx.getSystemService(android.content.Context.POWER_SERVICE)
            as android.os.PowerManager
        val ignoring = remember(checkTick) {
            pm.isIgnoringBatteryOptimizations(ctx.packageName)
        }
        Text("Battery exemption: " + if (ignoring) "ACTIVE" else "NOT active",
            color = if (ignoring) Color(0xFF1B7F3B) else Color(0xFFB00020),
            style = MaterialTheme.typography.titleSmall)
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp),
            modifier = Modifier.padding(top = 6.dp)) {
            if (!ignoring) {
                Button(onClick = {
                    val pkg = Uri.parse("package:${ctx.packageName}")
                    // dialog -> full exemption list -> app details -> tell the
                    // user the manual path; one of these always exists
                    val steps = listOf(
                        Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, pkg),
                        Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS),
                        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, pkg),
                    )
                    for (i in steps) {
                        try { ctx.startActivity(i); return@Button } catch (e: Exception) {}
                    }
                    android.widget.Toast.makeText(
                        ctx, "Open system settings: Apps > Remembrancer > " +
                            "Battery > Unrestricted",
                        android.widget.Toast.LENGTH_LONG).show()
                }) { Text("Exempt now") }
            }
            OutlinedButton(onClick = { checkTick++ }) { Text("Re-check") }
        }

        Spacer(Modifier.height(32.dp))
        Text("Remembrancer ${BuildConfig.VERSION_NAME}",
            style = MaterialTheme.typography.bodySmall)
    }
}
