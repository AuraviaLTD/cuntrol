package lol.cuntrol.app

import lol.cuntrol.core.Http
import lol.cuntrol.core.HttpNotSent
import lol.cuntrol.core.HttpRequest
import lol.cuntrol.core.HttpResponse
import lol.cuntrol.core.HttpUnclear
import okhttp3.Call
import okhttp3.EventListener
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/**
 * OkHttp without redirects, cookies or silent retries. Whether a failure happened
 * before or after the request left the phone decides between "provably not sent"
 * and "unclear"; an event listener records the moment the headers start to go out.
 */
class OkHttpHttp : Http {
    private val started = ConcurrentHashMap.newKeySet<Call>()

    private val client = OkHttpClient.Builder()
        .followRedirects(false)
        .followSslRedirects(false)
        .retryOnConnectionFailure(false)
        .connectTimeout(15, TimeUnit.SECONDS)
        .eventListener(object : EventListener() {
            override fun requestHeadersStart(call: Call) { started += call }
            override fun callEnd(call: Call) { started -= call }
            override fun callFailed(call: Call, ioe: IOException) = Unit
        })
        .build()

    override fun execute(request: HttpRequest): HttpResponse {
        val builder = Request.Builder().url(request.url)
        request.headers.forEach { (k, v) -> builder.header(k, v) }
        if (request.method == "POST") {
            builder.post((request.body ?: "").toRequestBody("application/json; charset=utf-8".toMediaType()))
        } else builder.get()
        val call = client.newBuilder()
            .callTimeout(request.timeoutMs, TimeUnit.MILLISECONDS)
            .readTimeout(request.timeoutMs, TimeUnit.MILLISECONDS)
            .build().newCall(builder.build())
        try {
            call.execute().use { r ->
                return HttpResponse(r.code, r.body?.string() ?: "", r.headers.toMultimap())
            }
        } catch (e: IOException) {
            val sent = started.remove(call)
            val reason = e.message ?: e.javaClass.simpleName
            throw if (sent) HttpUnclear(reason) else HttpNotSent(reason)
        } catch (e: IllegalArgumentException) {
            throw HttpNotSent("Ungültige Adresse.")
        } finally {
            started.remove(call)
        }
    }
}
