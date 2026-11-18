package com.remembrancer.mobile.ui

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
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
        Text("Keep audio on phone: ${cfg.keepDays} days after sending  (0 = delete right away)")
        Slider(value = keep, onValueChange = { keep = it },
            valueRange = 0f..30f, steps = 29,
            onValueChangeFinished = {
                scope.launch { settings.setKeepDays(keep.roundToInt()) }
            })

        Spacer(Modifier.height(24.dp))
        Text("Delivery (stored on server)", style = MaterialTheme.typography.titleMedium)
        var recip by remember(cfg.serverUrl) { mutableStateOf<String?>(null) }
        var recipErr by remember { mutableStateOf<String?>(null) }
        LaunchedEffect(cfg.serverUrl) {
            try {
                recip = com.remembrancer.mobile.net.ApiClient(cfg.serverUrl)
                    .getDelivery().joinToString(", ")
                recipErr = null
            } catch (e: Exception) {
                recipErr = "could not load: ${e.message}"
            }
        }
        when {
            recip == null && recipErr == null -> Text("loading...",
                style = MaterialTheme.typography.bodySmall)
            else -> {
                OutlinedTextField(
                    value = recip ?: "",
                    onValueChange = { recip = it },
                    label = { Text("Memo recipients (comma-separated)") },
                    modifier = Modifier.fillMaxWidth(),
                )
                recipErr?.let { Text(it, color = Color(0xFFB00020),
                                     style = MaterialTheme.typography.bodySmall) }
                Button(onClick = {
                    val list = (recip ?: "").split(',', '\n')
                        .map { it.trim() }.filter { it.isNotEmpty() }
                    scope.launch {
                        try {
                            com.remembrancer.mobile.net.ApiClient(cfg.serverUrl)
                                .setDelivery(list)
                            recip = list.joinToString(", ")
                            recipErr = null
                            android.widget.Toast.makeText(
                                ctx, "Saved on server",
                                android.widget.Toast.LENGTH_SHORT).show()
                        } catch (e: Exception) {
                            recipErr = e.message
                        }
                    }
                }, modifier = Modifier.padding(top = 6.dp)) { Text("Save recipients") }
                Text("Who receives the finished memo. Applies to app uploads " +
                     "and Resilio drops immediately.",
                     style = MaterialTheme.typography.bodySmall)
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
