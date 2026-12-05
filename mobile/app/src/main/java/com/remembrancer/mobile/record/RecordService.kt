package com.remembrancer.mobile.record

import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.MediaRecorder
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.work.BackoffPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.workDataOf
import com.remembrancer.mobile.MainActivity
import com.remembrancer.mobile.RemApp
import com.remembrancer.mobile.SessionRecord
import com.remembrancer.mobile.SessionsStore
import com.remembrancer.mobile.SettingsStore
import com.remembrancer.mobile.work.UploadWorker
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

data class RecSnapshot(
    val state: String = IDLE,
    val sid: String? = null,
    val client: String = "",
    /** recorded audio seconds in closed segments */
    val accumulatedMs: Long = 0,
    /** elapsedRealtime() when the open segment started */
    val segStartElapsed: Long = 0,
    /** session that just finished stopping (drives the grace-window card) */
    val lastSid: String? = null,
    /** epoch ms until which an auto-send countdown runs (0 = none) */
    val graceUntilMs: Long = 0,
) {
    fun activeMs(nowElapsed: Long): Long =
        accumulatedMs + if (state == RECORDING) (nowElapsed - segStartElapsed) else 0L

    companion object {
        const val IDLE = "idle"
        const val RECORDING = "recording"
        const val PAUSED = "paused"
    }
}

/** Process-wide bridge between the service and any Composable watching it. */
object RecordStateFlow {
    val snapshot = MutableStateFlow(RecSnapshot())
    fun set(v: RecSnapshot) { snapshot.value = v }
}

class RecordService : Service() {

    private var recorder: MediaRecorder? = null
    private var sid: String? = null
    private var segIdx = 0
    private var accumulatedMs = 0L
    private var segStart = 0L
    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val settings by lazy { SettingsStore(applicationContext) }

    override fun onBind(intent: Intent?): android.os.IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> start(intent.getStringExtra(EXTRA_SID) ?: newSid(),
                                  intent.getStringExtra(EXTRA_CLIENT).orEmpty(),
                                  intent.getIntExtra(EXTRA_SPEAKERS, 0))
            ACTION_PAUSE -> pauseSegment()
            ACTION_PAUSE_OR_TOGGLE -> when (RecordStateFlow.snapshot.value.state) {
                RecSnapshot.RECORDING -> pauseSegment()
                RecSnapshot.PAUSED -> if (sid != null) startSegment()
            }
            ACTION_RESUME -> if (recorder == null && sid != null) startSegment()
            ACTION_MARKER -> addMarker()
            ACTION_STOP -> stopRecording()
            ACTION_RESUME_SESSION -> intent.getStringExtra(EXTRA_SID)?.let { resumeSession(it) }
            ACTION_CANCEL_AUTO -> scope.launch { cancelAuto(intent.getStringExtra(EXTRA_SID)) }
            ACTION_SEND_NOW -> intent.getStringExtra(EXTRA_SID)?.let {
                sendNow(it, intent.getBooleanExtra(EXTRA_FORCE, false))
            }
        }
        return START_NOT_STICKY  // never resurrect mid-mic; orphans close on app open
    }

    // ---- lifecycle of a session -------------------------------------------

    private fun start(id: String, client: String, speakers: Int = 0) {
        if (recorder != null || sid != null) return
        sid = id
        segIdx = 0
        accumulatedMs = 0
        SessionsStore.upsert(SessionRecord(id = id, startedAtMs = System.currentTimeMillis(),
                                           client = client, numSpeakers = speakers))
        startSegment()
        ServiceCompat.startForeground(this, NOTIF_ID, buildNotif(),
            android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
    }

    private fun startSegment() {
        val s = sid ?: return
        val dir = SessionsStore.segmentsDir(s)
        val name = String.format(Locale.US, "seg%03d.m4a", segIdx)
        try {
            @Suppress("DEPRECATION")
            val mr = MediaRecorder().apply {
                setAudioSource(MediaRecorder.AudioSource.MIC)
                setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
                setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
                setAudioEncodingBitRate(128_000)
                setAudioSamplingRate(44_100)
                setOutputFile(java.io.File(dir, name).path)
                setOnErrorListener { _, what, extra ->
                    main.post { recorderDied("recorder error what=$what extra=$extra") }
                }
                prepare()
                start()
            }
            recorder = mr
            segStart = SystemClock.elapsedRealtime()
            val client = SessionsStore.get(s)?.client.orEmpty()
            RecordStateFlow.set((RecordStateFlow.snapshot.value ?: RecSnapshot()).copy(
                state = RecSnapshot.RECORDING, sid = s, client = client,
                accumulatedMs = accumulatedMs, segStartElapsed = segStart))
        } catch (e: Exception) {
            recorderDied("could not open mic: ${e.message}")
        }
    }

    private fun closeSegment() {
        val mr = recorder ?: return
        val s = sid ?: return
        val dur = SystemClock.elapsedRealtime() - segStart
        val name = String.format(Locale.US, "seg%03d.m4a", segIdx)
        recorder = null
        var kept = true
        try {
            mr.stop()
        } catch (e: RuntimeException) {
            kept = false  // sub-slash-no-data segment: drop it entirely
        } finally {
            runCatching { mr.reset(); mr.release() }
        }
        if (kept) {
            SessionsStore.update(s) { rec ->
                rec.copy(segments = rec.segments +
                    com.remembrancer.mobile.Segment(name, dur / 1000.0))
            }
            segIdx++
            accumulatedMs += dur
        } else {
            runCatching { java.io.File(SessionsStore.segmentsDir(s), name).delete() }
        }
    }

    private fun pauseSegment() {
        if (recorder == null || sid == null) return
        closeSegment()
        RecordStateFlow.set(RecordStateFlow.snapshot.value.copy(
            state = RecSnapshot.PAUSED, accumulatedMs = accumulatedMs))
        refreshNotif()
    }

    private fun addMarker() {
        val s = sid ?: return
        val activeSec = accumulatedMs / 1000.0 +
            if (recorder != null) (SystemClock.elapsedRealtime() - segStart) / 1000.0 else 0.0
        SessionsStore.update(s) { it.copy(markers = it.markers + activeSec) }
    }

    private fun stopRecording() {
        val s = sid ?: return
        closeSegment()
        sid = null
        RecordStateFlow.set(RecSnapshot())
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        scope.launch {
            val st = settings.first()
            if (st.autoSend) {
                SessionsStore.update(s) { it.copy(state = SessionRecord.QUEUED) }
                UploadWorker.enqueue(applicationContext, s, st.autoSendDelaySec,
                    st.serverUrl, wifiOnly = st.wifiOnly)
                if (st.autoSendDelaySec > 0) showGraceNotif(s, st.autoSendDelaySec)
                else showPlain(s, "Sending now", "uploading to the server")
                RecordStateFlow.set(RecSnapshot(
                    lastSid = s,
                    graceUntilMs = System.currentTimeMillis() +
                        st.autoSendDelaySec * 1000L))
            } else {
                SessionsStore.update(s) { it.copy(state = SessionRecord.AWAITING) }
                showAwaitingNotif(s)
                RecordStateFlow.set(RecSnapshot(lastSid = s))
            }
        }
    }

    private fun recorderDied(msg: String) {
        val s = sid
        closeSegment()
        sid = null
        RecordStateFlow.set(RecSnapshot())
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        if (s != null) {
            SessionsStore.update(s) { it.copy(lastError = msg) }
            showPlain(s, "Recording stopped early", msg)
        }
    }

    private fun cancelAuto(sidX: String?) {
        val s = sidX ?: return
        WorkManager.getInstance(applicationContext).cancelUniqueWork("upload-$s")
        SessionsStore.update(s) { it.copy(state = SessionRecord.AWAITING) }
        RecordStateFlow.set(RecordStateFlow.snapshot.value.copy(graceUntilMs = 0))
        showAwaitingNotif(s)
    }

    private fun sendNow(s: String, force: Boolean) {
        scope.launch {
            val st = settings.first()
            SessionsStore.update(s) { it.copy(state = SessionRecord.QUEUED) }
            UploadWorker.enqueue(applicationContext, s, 0, st.serverUrl,
                wifiOnly = st.wifiOnly, force = force)
            RecordStateFlow.set(RecordStateFlow.snapshot.value.copy(graceUntilMs = 0))
            showPlain(s, if (force) "Sending now (any network)" else "Sending now",
                "uploading to the server")
        }
    }

    /** Re-open a stopped-but-not-yet-uploaded session and keep recording.
     *  Cancels any queued/grace upload first; appending starts a fresh
     *  segment whose timeline continues the accumulated one. */
    private fun resumeSession(s: String) {
        if (sid != null) return  // already recording (something else)
        val rec = SessionsStore.get(s) ?: return
        if (rec.state == SessionRecord.UPLOADED) {
            showPlain(s, "Cannot resume", "recording already uploaded")
            return
        }
        if (rec.state == SessionRecord.RECORDING) return
        WorkManager.getInstance(applicationContext).cancelUniqueWork("upload-$s")
        (getSystemService(Context.NOTIFICATION_SERVICE)
            as android.app.NotificationManager).cancel(s.hashCode())
        sid = s
        segIdx = rec.segments.size
        accumulatedMs = (rec.segments.sumOf { it.durationSec } * 1000).toLong()
        SessionsStore.update(s) {
            it.copy(state = SessionRecord.RECORDING, lastError = null,
                    uploadPct = null)
        }
        startSegment()
        ServiceCompat.startForeground(this, NOTIF_ID, buildNotif(),
            android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
    }

    // ---- notifications ------------------------------------------------------

    private fun pi(action: String, s: String?): PendingIntent {
        val i = Intent(this, RecordService::class.java).setAction(action)
        if (s != null) i.putExtra(EXTRA_SID, s)
        return PendingIntent.getService(this, action.hashCode(), i,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    private fun openAppPending(s: String?): PendingIntent {
        val i = Intent(this, MainActivity::class.java)
            .setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        if (s != null) i.putExtra(MainActivity.EXTRA_REVIEW_SID, s)
        return PendingIntent.getActivity(this, s?.hashCode() ?: 0, i,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    private fun fmtClock(ms: Long): String {
        val t = ms / 1000
        return String.format(Locale.US, "%d:%02d", t / 60, t % 60)
    }

    private fun buildNotif(): Notification {
        val active = if (RecordStateFlow.snapshot.value.state == RecSnapshot.RECORDING)
            accumulatedMs + (SystemClock.elapsedRealtime() - segStart) else accumulatedMs
        val client = SessionsStore.get(sid ?: "")?.client.orEmpty()
        val title = if (client.isNotBlank()) "Recording: $client" else "Recording"
        val sub = if (RecordStateFlow.snapshot.value.state == RecSnapshot.PAUSED)
            "paused at ${fmtClock(active)}" else fmtClock(active)
        val b = NotificationCompat.Builder(this, RemApp.CHANNEL_RECORDING)
            .setSmallIcon(android.R.drawable.presence_audio_online)
            .setContentTitle(title).setContentText(sub)
            .setOngoing(true)
            .setContentIntent(openAppPending(sid))
            .addAction(0, if (RecordStateFlow.snapshot.value.state ==
                RecSnapshot.RECORDING) "Pause" else "Resume", pi(ACTION_PAUSE_OR_TOGGLE, sid))
            .addAction(0, "Mark", pi(ACTION_MARKER, sid))
            .addAction(0, "Stop", pi(ACTION_STOP, sid))
        return b.build()
    }

    private fun refreshNotif() {
        if (sid != null) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE)
                as android.app.NotificationManager
            nm.notify(NOTIF_ID, buildNotif())
        }
    }

    private fun showGraceNotif(s: String, graceSec: Int) {
        val n = NotificationCompat.Builder(this, RemApp.CHANNEL_STATUS)
            .setSmallIcon(android.R.drawable.presence_audio_online)
            .setContentTitle("Meeting ready")
            .setContentText("Sending in ${graceSec}s - tap to review or cancel")
            .setAutoCancel(true).setContentIntent(openAppPending(s))
            .addAction(0, "Cancel auto", pi(ACTION_CANCEL_AUTO, s))
            .build()
        (getSystemService(Context.NOTIFICATION_SERVICE)
            as android.app.NotificationManager).notify(s.hashCode(), n)
    }

    private fun showAwaitingNotif(s: String) {
        val n = NotificationCompat.Builder(this, RemApp.CHANNEL_STATUS)
            .setSmallIcon(android.R.drawable.presence_audio_online)
            .setContentTitle("Meeting saved - not sent")
            .setContentText("Tap to review, or Send to upload now")
            .setAutoCancel(true).setContentIntent(openAppPending(s))
            .addAction(0, "Send", pi(ACTION_SEND_NOW, s))
            .build()
        (getSystemService(Context.NOTIFICATION_SERVICE)
            as android.app.NotificationManager).notify(s.hashCode(), n)
    }

    private fun showPlain(s: String, title: String, body: String) {
        val n = NotificationCompat.Builder(this, RemApp.CHANNEL_STATUS)
            .setSmallIcon(android.R.drawable.presence_audio_online)
            .setContentTitle(title).setContentText(body)
            .setAutoCancel(true).setContentIntent(openAppPending(s))
            .build()
        (getSystemService(Context.NOTIFICATION_SERVICE)
            as android.app.NotificationManager).notify(s.hashCode(), n)
    }

    override fun onDestroy() {
        super.onDestroy()
        if (sid != null) {  // process is going away: close out honestly
            closeSegment()
            SessionsStore.update(sid!!) {
                it.copy(state = SessionRecord.AWAITING)
            }
        }
        scope.cancel()
    }

    companion object {
        const val ACTION_START = "com.remembrancer.mobile.START"
        const val ACTION_PAUSE = "com.remembrancer.mobile.PAUSE"
        const val ACTION_RESUME = "com.remembrancer.mobile.RESUME"
        const val ACTION_PAUSE_OR_TOGGLE = "com.remembrancer.mobile.TOGGLE"
        const val ACTION_MARKER = "com.remembrancer.mobile.MARKER"
        const val ACTION_STOP = "com.remembrancer.mobile.STOP"
        const val ACTION_CANCEL_AUTO = "com.remembrancer.mobile.CANCEL_AUTO"
        const val ACTION_SEND_NOW = "com.remembrancer.mobile.SEND_NOW"
        const val ACTION_RESUME_SESSION = "com.remembrancer.mobile.RESUME_SESSION"
        const val EXTRA_SID = "sid"
        const val EXTRA_CLIENT = "client"
        const val EXTRA_SPEAKERS = "speakers"
        const val EXTRA_FORCE = "force"
        private const val NOTIF_ID = 1001

        fun newSid(): String = "rec-" + SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US)
            .format(Date())
    }
}

/** Toggler for the PAUSE notification action (one button, both directions). */
