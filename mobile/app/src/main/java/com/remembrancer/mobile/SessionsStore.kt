package com.remembrancer.mobile

import android.content.Context
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import java.io.File
import java.io.RandomAccessFile

/**
 * Local session index: one JSON file, whole-list read/write. Single-process
 * app, guarded by a monitor; volume (a few dozen rows) makes this plenty.
 */
@Serializable
data class Segment(
    val name: String,
    val durationSec: Double,
    val kept: Boolean = true,
)

@Serializable
data class SessionRecord(
    val id: String,
    val startedAtMs: Long,
    val client: String = "",
    val numSpeakers: Int = 0,          // 0 = auto (not sent); per-recording
    val markers: List<Double> = emptyList(),      // active-audio seconds
    val segments: List<Segment> = emptyList(),
    val state: String = RECORDING,                // see consts
    val jobId: String? = null,
    val lastError: String? = null,
    val uploadedAtMs: Long? = null,
    val uploadPct: Int? = null,                   // live upload progress
) {
    fun activeSec(): Double = segments.filter { it.kept }
        .sumOf { it.durationSec }

    companion object {
        const val RECORDING = "recording"
        const val AWAITING = "awaiting_send"   // manual mode / cancelled grace
        const val QUEUED = "queued"            // grace window or retry pending
        const val UPLOADED = "uploaded"
        const val FAILED = "failed"
        const val DISCARDED = "discarded"
    }
}

object SessionsStore {
    private lateinit var file: File
    private lateinit var segmentsRoot: File
    private val json = Json { ignoreUnknownKeys = true; prettyPrint = true }
    private val lst = ListSerializer(SessionRecord.serializer())
    private val lock = Any()

    fun init(ctx: Context) {
        file = File(ctx.filesDir, "sessions.json")
        segmentsRoot = File(ctx.filesDir, "segments").apply { mkdirs() }
    }

    fun segmentsDir(sid: String): File =
        File(segmentsRoot, sid).apply { mkdirs() }

    fun load(): MutableList<SessionRecord> = synchronized(lock) {
        if (!file.exists()) mutableListOf()
        else json.decodeFromString(lst, file.readText()).toMutableList()
    }

    fun save(list: List<SessionRecord>) = synchronized(lock) {
        file.writeText(json.encodeToString(lst, list))
    }

    fun get(sid: String): SessionRecord? = load().firstOrNull { it.id == sid }

    fun upsert(rec: SessionRecord) = synchronized(lock) {
        val l = load()
        val i = l.indexOfFirst { it.id == rec.id }
        if (i >= 0) l[i] = rec else l.add(rec)
        save(l)
    }

    fun update(sid: String, f: (SessionRecord) -> SessionRecord) =
        synchronized(lock) { get(sid)?.let { upsert(f(it)) } }

    /** Approximate duration for a segment left open by a process death. */
    fun durationFromSize(f: File): Double =
        try {
            RandomAccessFile(f, "r").use { it.length() } * 8.0 / 128_000.0
        } catch (e: Exception) { 0.0 }

    /** Drop local audio + records past the retention window. */
    fun sweep(keepDays: Int) = synchronized(lock) {
        val now = System.currentTimeMillis()
        val l = load()
        val dead = l.filter { r ->
            (r.state == SessionRecord.UPLOADED && r.uploadedAtMs != null &&
                now - r.uploadedAtMs > keepDays * 86_400_000L) ||
            r.state == SessionRecord.DISCARDED
        }
        dead.forEach { r ->
            runCatching { segmentsDir(r.id).deleteRecursively() }
        }
        save(l.filterNot { r -> dead.any { it.id == r.id } })
    }
}
