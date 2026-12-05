package com.remembrancer.mobile.work

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.work.BackoffPolicy
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import com.remembrancer.mobile.MainActivity
import com.remembrancer.mobile.RemApp
import com.remembrancer.mobile.SessionRecord
import com.remembrancer.mobile.SessionsStore
import com.remembrancer.mobile.net.ApiClient
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * Uploads one session's kept segments. Unique work name "upload-$sid" so the
 * grace window can be cancelled (cancelUniqueWork) or replaced (Send now).
 */
class UploadWorker(ctx: Context, params: WorkerParameters)
    : CoroutineWorker(ctx, params) {

    override suspend fun doWork(): Result {
        val sid = inputData.getString(KEY_SID) ?: return Result.failure()
        val server = inputData.getString(KEY_SERVER) ?: return Result.failure()
        val session = SessionsStore.get(sid) ?: return Result.success()
        if (session.state == SessionRecord.UPLOADED ||
            session.state == SessionRecord.DISCARDED) return Result.success()

        val kept = session.segments.filter { it.kept }
        if (kept.isEmpty()) {
            SessionsStore.update(sid) { it.copy(state = SessionRecord.DISCARDED) }
            return Result.success()
        }
        val dir = SessionsStore.segmentsDir(sid)
        val files = kept.map { File(dir, it.name) }
        if (files.any { !it.exists() || it.length() < 512 }) {
            fail(sid, "segment file(s) missing on this phone; nothing to retry")
            return Result.success()   // retrying cannot fix this
        }

        // Re-map marker timestamps onto the concatenated audio the server
        // builds from kept segments only: a marker survives iff its segment
        // survived, shifted by the total duration of earlier KEPT segments.
        var cumAll = 0.0
        var cumKept = 0.0
        val newMarkers = mutableListOf<Double>()
        for (seg in session.segments) {
            val s0 = cumAll
            if (seg.kept) for (m in session.markers)
                if (m >= s0 && m < s0 + seg.durationSec) newMarkers.add(cumKept + (m - s0))
            if (seg.kept) cumKept += seg.durationSec
            cumAll += seg.durationSec
        }

        val manifest = buildJsonObject {
            put("recorded_at", session.startedAtMs / 1000.0)
            put("audio_sec", round1(session.activeSec()))
            put("client", session.client)
            if (session.client.isNotBlank()) put("hotwords", session.client)
            // per-recording override; absent = server default (auto)
            if (session.numSpeakers > 0) put("num_speakers", session.numSpeakers)
            putJsonArray("markers") { newMarkers.forEach { add(round1(it)) } }
            put("auto_send", true)      // the send decision was made client-side
            put("grace_s", 0)
        }.toString()

        // throttle progress writes: whole percents, max ~2/s
        var lastPct = -1
        var lastAt = 0L
        return try {
            val jobId = ApiClient(server).upload(files, manifest) { pct ->
                val now = SystemClock.elapsedRealtime()
                if (pct != lastPct && now - lastAt > 400) {
                    lastPct = pct; lastAt = now
                    SessionsStore.update(sid) { it.copy(uploadPct = pct) }
                }
            }
            SessionsStore.update(sid) {
                it.copy(state = SessionRecord.UPLOADED, jobId = jobId,
                        uploadedAtMs = System.currentTimeMillis(),
                        lastError = null, uploadPct = null)
            }
            notify(sid, "Uploaded", "server transcribing - watch the Jobs tab", false)
            Result.success()
        } catch (e: Exception) {
            SessionsStore.update(sid) { it.copy(uploadPct = null) }
            if (runAttemptCount >= 5) {
                fail(sid, e.message ?: "upload failed")
                Result.success()   // stop hammering; user retries from the app
            } else Result.retry()
        }
    }

    private fun fail(sid: String, msg: String) {
        SessionsStore.update(sid) { it.copy(state = SessionRecord.FAILED,
                                            lastError = msg.take(300)) }
        notify(sid, "Upload failed - tap to retry", msg.take(120), true)
    }

    private fun notify(sid: String, title: String, body: String, alert: Boolean) {
        val open = PendingIntent.getActivity(
            applicationContext, sid.hashCode(),
            Intent(applicationContext, MainActivity::class.java)
                .putExtra(MainActivity.EXTRA_REVIEW_SID, sid)
                .setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = NotificationCompat.Builder(applicationContext, RemApp.CHANNEL_STATUS)
            .setSmallIcon(android.R.drawable.presence_audio_online)
            .setContentTitle(title).setContentText(body)
            .setAutoCancel(true).setContentIntent(open)
            .build()
        (applicationContext.getSystemService(Context.NOTIFICATION_SERVICE)
            as android.app.NotificationManager).notify(sid.hashCode(), n)
    }

    private fun round1(d: Double): Double = Math.round(d * 10) / 10.0

    companion object {
        const val KEY_SID = "sid"
        const val KEY_SERVER = "server"
        const val KEY_FORCE = "force"

        /** wifiOnly holds uploads for an unmetered network; force (manual
         *  "Send now") always overrides it - the tap IS the intent. */
        fun enqueue(ctx: Context, sid: String, delaySec: Int, serverUrl: String,
                    wifiOnly: Boolean = false, force: Boolean = false) {
            val b = OneTimeWorkRequestBuilder<UploadWorker>()
                .setInputData(workDataOf(KEY_SID to sid, KEY_SERVER to serverUrl,
                                         KEY_FORCE to force))
                .setInitialDelay(delaySec.toLong(), TimeUnit.SECONDS)
                .setBackoffCriteria(BackoffPolicy.LINEAR, 30, TimeUnit.SECONDS)
            if (wifiOnly && !force) {
                b.setConstraints(androidx.work.Constraints.Builder()
                    .setRequiredNetworkType(
                        androidx.work.NetworkType.UNMETERED).build())
            }
            WorkManager.getInstance(ctx)
                .enqueueUniqueWork("upload-$sid", ExistingWorkPolicy.REPLACE, b.build())
        }
    }
}
