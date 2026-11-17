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
        OutlinedButton(onClick = {
            // Pixels aggressively suspend background mics; exemption is the
            // difference between a 2-hour meeting captured and a silent file.
            val i = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.parse("package:${ctx.packageName}"))
            runCatching { ctx.startActivity(i) }.onFailure {
                ctx.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:${ctx.packageName}")))
            }
        }) { Text("Exempt from battery optimization") }

        Spacer(Modifier.height(32.dp))
        Text("Remembrancer ${BuildConfig.VERSION_NAME}",
            style = MaterialTheme.typography.bodySmall)
    }
}
