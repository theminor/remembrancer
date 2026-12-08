package com.remembrancer.mobile.net

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.buffer
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

/** RequestBody wrapper reporting 0..100 as bytes are written to the socket. */
private fun RequestBody.withProgress(onProgress: (Int) -> Unit): RequestBody =
    object : RequestBody() {
        override fun contentType() = this@withProgress.contentType()
        override fun contentLength() = this@withProgress.contentLength()
        override fun writeTo(sink: okio.BufferedSink) {
            val total = contentLength().coerceAtLeast(1L)
            var lastPct = -1
            var written = 0L
            val counting = object : okio.ForwardingSink(sink) {
                override fun write(source: okio.Buffer, byteCount: Long) {
                    super.write(source, byteCount)
                    written += byteCount
                    val pct = ((written * 100) / total).toInt().coerceAtMost(100)
                    if (pct != lastPct) { lastPct = pct; onProgress(pct) }
                }
            }
            val buffered = counting.buffer()
            this@withProgress.writeTo(buffered)
            buffered.flush()
        }
    }

/** One row of the server's derived job list (extra fields ignored). */
@Serializable
data class JobInfo(
    val job_id: String = "",
    val status: String = "queued",
    val has_docx: Boolean = false,
    val error: String? = null,
    val sent_to: String? = null,
    val docx: String? = null,
    val stages: Map<String, String> = emptyMap(),
    val progress: JobProgress? = null,
)

@Serializable
data class JobProgress(
    val stage: String = "",
    val elapsed_s: Int = 0,
    val pct_approx: Int = 0,   // server-estimated, only for transcribing
)

@Serializable
data class ServerSettings(
    val delivery: DeliveryS = DeliveryS(),
    val watch: WatchS = WatchS(),
    val asr: AsrS = AsrS(),
    val paths: PathsS = PathsS(),
    val providers: ProvidersS = ProvidersS(),
) {
    @Serializable
    data class DeliveryS(
        val email_to: List<String> = emptyList(),
        val failure_email_to: List<String> = emptyList(),
        val sender_name: String? = null,
        val include_transcript: Boolean? = null,
    )
    @Serializable
    data class WatchS(
        val delete_after_process: Boolean? = null,
        val hotwords: String? = null,
    )
    @Serializable
    data class AsrS(val diarize: Boolean? = null, val model: String? = null,
                    val num_speakers: Int? = null)
    @Serializable
    data class PathsS(val audio_retention_days: Int? = null)
    @Serializable
    data class ProvidersS(val default: DefaultS = DefaultS())
    @Serializable
    data class DefaultS(val model: String? = null)
}

@Serializable
data class ModelList(
    val llm: List<String> = emptyList(),
    val asr: List<String> = emptyList(),
    val llm_error: String? = null,
    val asr_error: String? = null,
)

@Serializable
data class Check(val ok: Boolean = false, val code: Int = 0,
                 val error: String? = null)

@Serializable
data class ServerStatus(
    val asr: Check = Check(),
    val llm: Check = Check(),
    val watch: WatchAlive = WatchAlive(),
    val disk_free_gb: Double? = null,
) {
    @Serializable
    data class WatchAlive(val active: Boolean = false,
                          val folder_exists: Boolean = false)
}

@Serializable
data class JobList(val jobs: List<JobInfo> = emptyList())

class ApiClient(val server: String) {

    private val json = Json { ignoreUnknownKeys = true }
    private val http = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .writeTimeout(10, TimeUnit.MINUTES)   // 2-hour meetings over tailnet
        .readTimeout(60, TimeUnit.SECONDS)
        .callTimeout(15, TimeUnit.MINUTES)
        .build()

    /** Upload kept segments + manifest JSON; returns the server job id.
     *  onProgress receives 0..100 as bytes leave the phone. */
    suspend fun upload(files: List<File>, manifestJson: String,
                      onProgress: (Int) -> Unit = {}): String =
        withContext(Dispatchers.IO) {
            val body = MultipartBody.Builder().setType(MultipartBody.FORM)
                .addFormDataPart("manifest", manifestJson)
            files.forEach { f ->
                body.addFormDataPart("segments", f.name,
                    f.asRequestBody("audio/mp4".toMediaType())
                        .withProgress(onProgress))
            }
            val req = Request.Builder().url("$server/api/upload")
                .post(body.build()).build()
            http.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful)
                    throw IOException("upload ${resp.code}: ${text.take(200)}")
                text.jsonField("job_id")
                    ?: throw IOException("no job_id in response: ${text.take(120)}")
            }
        }

    suspend fun jobs(limit: Int = 30): List<JobInfo> = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$server/api/jobs?limit=$limit").build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("jobs ${resp.code}")
            json.decodeFromString(JobList.serializer(), resp.body?.string() ?: "{}").jobs
        }
    }

    suspend fun rerun(jobId: String): String = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$server/api/jobs/$jobId/rerun")
            .post(okhttp3.RequestBody.create(null, ByteArray(0))).build()
        http.newCall(req).execute().use { resp ->
            val text = resp.body?.string().orEmpty()
            if (!resp.isSuccessful)
                throw IOException("rerun ${resp.code}: ${text.take(200)}")
            text.jsonField("job_id") ?: throw IOException("no job_id from rerun")
        }
    }

    fun docxUrl(jobId: String): String = "$server/api/jobs/$jobId/docx"

    /** Server-side settings (typed whitelist view; see SETTINGS_SPEC). */
    suspend fun getServerSettings(): ServerSettings = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$server/api/settings").build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("settings ${resp.code}")
            json.decodeFromString(ServerSettings.serializer(),
                resp.body?.string() ?: "{}")
        }
    }

    /** patch keys are the flat dotted names the server whitelists. */
    suspend fun saveServerSettings(patch: Map<String, Any>): ServerSettings =
        withContext(Dispatchers.IO) {
            val payload = buildJsonObject {
                patch.forEach { (k, v) ->
                    when (v) {
                        is Boolean -> put(k, v)
                        is Int -> put(k, v)
                        is String -> put(k, v)
                        is List<*> -> putJsonArray(k) {
                            v.forEach { add(it.toString()) }
                        }
                    }
                }
            }.toString()
            val req = Request.Builder().url("$server/api/settings")
                .post(payload.toRequestBody("application/json".toMediaType())).build()
            http.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    val detail = try {
                        ((json.parseToJsonElement(text) as? JsonObject)
                            ?.get("detail"))?.toString()?.trim('"')
                    } catch (e: Exception) {
                        null
                    }
                    throw IOException(detail ?: "settings update failed (${resp.code})")
                }
                json.decodeFromString(ServerSettings.serializer(), text)
            }
        }

    suspend fun getModels(): ModelList = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$server/api/models").build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("models ${resp.code}")
            json.decodeFromString(ModelList.serializer(),
                resp.body?.string() ?: "{}")
        }
    }

    suspend fun getStatus(): ServerStatus = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$server/api/status").build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("status ${resp.code}")
            json.decodeFromString(ServerStatus.serializer(),
                resp.body?.string() ?: "{}")
        }
    }

    suspend fun testEmail() = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$server/api/test-email")
            .post("{}".toRequestBody("application/json".toMediaType())).build()
        http.newCall(req).execute().use { resp ->
            val text = resp.body?.string().orEmpty()
            if (!resp.isSuccessful)
                throw IOException(text.take(200).ifBlank {
                    "test email failed (${resp.code})"
                })
        }
    }

    private fun String.jsonField(key: String): String? = try {
        val obj = json.parseToJsonElement(this) as? JsonObject
        obj?.get(key)?.toString()?.trim('"')?.takeIf { it.isNotEmpty() }
    } catch (e: Exception) {
        null
    }
}
