package com.remembrancer.mobile.net

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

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
)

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

    /** Upload kept segments + manifest JSON; returns the server job id. */
    suspend fun upload(files: List<File>, manifestJson: String): String =
        withContext(Dispatchers.IO) {
            val body = MultipartBody.Builder().setType(MultipartBody.FORM)
                .addFormDataPart("manifest", manifestJson)
            files.forEach { f ->
                body.addFormDataPart("segments", f.name,
                    f.asRequestBody("audio/mp4".toMediaType()))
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

    /** Server-side delivery recipients (who gets the finished memo). */
    suspend fun getDelivery(): List<String> = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$server/api/settings").build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IOException("settings ${resp.code}")
            val root = json.parseToJsonElement(resp.body?.string() ?: "{}")
                as? JsonObject
            val arr = (root?.get("delivery") as? JsonObject)?.get("email_to")
                as? JsonArray
            arr?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: emptyList()
        }
    }

    suspend fun setDelivery(addresses: List<String>) = withContext(Dispatchers.IO) {
        val payload = buildJsonObject {
            putJsonObject("delivery") {
                putJsonArray("email_to") { addresses.forEach { add(it) } }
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
        }
    }

    private fun String.jsonField(key: String): String? = try {
        val obj = json.parseToJsonElement(this) as? JsonObject
        obj?.get(key)?.toString()?.trim('"')?.takeIf { it.isNotEmpty() }
    } catch (e: Exception) {
        null
    }
}
