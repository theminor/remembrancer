package com.remembrancer.mobile

import android.content.Context
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.dataStore by preferencesDataStore(name = "settings")

data class AppSettings(
    val serverUrl: String,
    val autoSend: Boolean,
    val autoSendDelaySec: Int,
    val keepDays: Int,
    val wifiOnly: Boolean,
    val addrHistory: List<String>,
    val clientHistory: List<String>,
)

class SettingsStore(private val ctx: Context) {
    private val ds get() = ctx.dataStore

    val flow: Flow<AppSettings> = ds.data.map { p ->
        AppSettings(
            serverUrl = p[KEY_SERVER] ?: BuildConfig.DEFAULT_SERVER,
            autoSend = p[KEY_AUTO_SEND] ?: true,
            autoSendDelaySec = (p[KEY_GRACE] ?: 30).coerceIn(0, 90),
            keepDays = p[KEY_KEEP_DAYS] ?: 7,
            wifiOnly = p[KEY_WIFI_ONLY] ?: true,
            addrHistory = p[KEY_ADDR_HIST].orEmpty()
                .split('\n').map { it.trim() }.filter { it.isNotEmpty() },
            clientHistory = p[KEY_HISTORY].orEmpty()
                .split('\n').map { it.trim() }.filter { it.isNotEmpty() },
        )
    }

    suspend fun first(): AppSettings = flow.first()

    suspend fun setServer(url: String) = ds.edit {
        // strip whitespace AND trailing slashes: "...:8401/" produced
        // "//api/..." requests that 404'd before the server learned to cope
        it[KEY_SERVER] = url.trim().trimEnd('/')
    }
    suspend fun setAutoSend(v: Boolean) = ds.edit { it[KEY_AUTO_SEND] = v }
    suspend fun setGrace(sec: Int) = ds.edit { it[KEY_GRACE] = sec.coerceIn(0, 90) }
    suspend fun setKeepDays(d: Int) = ds.edit { it[KEY_KEEP_DAYS] = d.coerceIn(0, 60) }
    suspend fun setWifiOnly(v: Boolean) = ds.edit { it[KEY_WIFI_ONLY] = v }

    /** recipient addresses ever saved, for tap-to-toggle chips */
    suspend fun rememberAddresses(addrs: List<String>) {
        val clean = addrs.map { it.trim() }.filter { it.isNotEmpty() }
        if (clean.isEmpty()) return
        ds.edit { p ->
            val cur = p[KEY_ADDR_HIST].orEmpty().split('\n')
                .map { it.trim() }.filter { it.isNotEmpty() }
            p[KEY_ADDR_HIST] = (clean + cur.filterNot {
                clean.any { c -> c.equals(it, ignoreCase = true) }
            }).take(15).joinToString("\n")
        }
    }

    suspend fun rememberClient(name: String) {
        val clean = name.trim()
        if (clean.isEmpty()) return
        ds.edit { p ->
            val cur = p[KEY_HISTORY].orEmpty().split('\n')
                .map { it.trim() }.filter { it.isNotEmpty() }
            p[KEY_HISTORY] = (listOf(clean) + cur.filter {
                !it.equals(clean, ignoreCase = true)
            }).take(25).joinToString("\n")
        }
    }

    companion object {
        private val KEY_SERVER = stringPreferencesKey("server_url")
        private val KEY_AUTO_SEND = booleanPreferencesKey("auto_send")
        private val KEY_GRACE = intPreferencesKey("grace_s")
        private val KEY_KEEP_DAYS = intPreferencesKey("keep_days")
        private val KEY_WIFI_ONLY = booleanPreferencesKey("wifi_only")
        private val KEY_ADDR_HIST = stringPreferencesKey("addr_history")
        private val KEY_HISTORY = stringPreferencesKey("client_history")
    }
}
