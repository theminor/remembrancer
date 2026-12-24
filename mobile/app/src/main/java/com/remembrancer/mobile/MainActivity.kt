package com.remembrancer.mobile

import android.Manifest
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Settings
import androidx.compose.ui.Modifier
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import com.remembrancer.mobile.ui.JobsTab
import com.remembrancer.mobile.ui.RecordTab
import com.remembrancer.mobile.ui.ReviewTab
import com.remembrancer.mobile.ui.SettingsTab
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {

    companion object {
        const val EXTRA_REVIEW_SID = "review_sid"

        /** Set from notification taps (incl. before onCreate); AppRoot consumes it. */
        val reviewTarget = mutableStateOf<String?>(null)

        /** sid shown by the review route (set immediately before navigating). */
        val reviewedSid = mutableStateOf<String?>(null)

        /** set to a tab route to force a switch (e.g. auto-jump after send). */
        val tabTarget = mutableStateOf<String?>(null)
    }

    private val settings by lazy { SettingsStore(this) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handleOrphans()
        lifecycleScope.launch { SessionsStore.sweep(settings.first().keepDays) }
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
            android.content.pm.PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 77)
        }
        intent?.getStringExtra(EXTRA_REVIEW_SID)?.let { reviewTarget.value = it }
        setContent { MaterialTheme { AppRoot() } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra(EXTRA_REVIEW_SID)?.let { reviewTarget.value = it }
    }

    /** A segment left open by a process death becomes an estimable segment. */
    private fun handleOrphans() {
        SessionsStore.load()
            .filter { it.state == SessionRecord.RECORDING }
            .forEach { rec ->
                val dir = SessionsStore.segmentsDir(rec.id)
                val listed = rec.segments.map { it.name }.toSet()
                val extra = dir.listFiles()
                    ?.filter { it.name !in listed && it.length() > 1024 }
                    ?.sortedBy { it.name } ?: emptyList()
                val segs = rec.segments + extra.map {
                    Segment(it.name, SessionsStore.durationFromSize(it))
                }
                SessionsStore.update(rec.id) {
                    it.copy(segments = segs, state = SessionRecord.AWAITING,
                            lastError = "recovered after app restart")
                }
                val open = PendingIntent.getActivity(
                    this, rec.id.hashCode(),
                    Intent(this, MainActivity::class.java)
                        .putExtra(EXTRA_REVIEW_SID, rec.id),
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                NotificationCompat.Builder(this, RemApp.CHANNEL_STATUS)
                    .setSmallIcon(android.R.drawable.presence_audio_online)
                    .setContentTitle("Recording recovered")
                    .setContentText("Tap to review and send")
                    .setAutoCancel(true).setContentIntent(open).build()
                    .also {
                        (getSystemService(NOTIFICATION_SERVICE) as NotificationManager)
                            .notify(rec.id.hashCode(), it)
                    }
            }
    }
}

private data class Tab(val route: String, val label: String,
                       val icon: androidx.compose.ui.graphics.vector.ImageVector)

@Composable
fun AppRoot() {
    val nav = rememberNavController()
    val tabs = listOf(
        Tab("record", "Record", Icons.Default.Mic),
        Tab("jobs", "Jobs", Icons.Default.History),
        Tab("settings", "Settings", Icons.Default.Settings),
    )
    Scaffold(bottomBar = {
        NavigationBar {
            val backStack by nav.currentBackStackEntryAsState()
            tabs.forEach { t ->
                NavigationBarItem(
                    selected = backStack?.destination?.route == t.route,
                    onClick = {
                        nav.navigate(t.route) {
                            popUpTo(tabs.first().route) { inclusive = false }
                        }
                    },
                    icon = { androidx.compose.material3.Icon(t.icon, contentDescription = t.label) },
                    label = { Text(t.label) },
                )
            }
        }
    }) { padding ->
        NavHost(nav, startDestination = "record", modifier = Modifier.padding(padding)) {
            composable("record") { RecordTab(nav) }
            composable("jobs") { JobsTab() }
            composable("settings") { SettingsTab() }
            composable("review") {
                ReviewTab(MainActivity.reviewedSid.value ?: "", nav)
            }
        }
    }

    val target = MainActivity.reviewTarget.value
    LaunchedEffect(target) {
        if (target != null) {
            MainActivity.reviewedSid.value = target
            nav.navigate("review")
            MainActivity.reviewTarget.value = null
        }
    }
    val tabJump = MainActivity.tabTarget.value
    LaunchedEffect(tabJump) {
        if (tabJump != null) {
            nav.navigate(tabJump) {
                popUpTo(tabs.first().route) { inclusive = false }
            }
            MainActivity.tabTarget.value = null
        }
    }
}
