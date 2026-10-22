package com.smartattend.app

import com.smartattend.app.api.NativeApi
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.util.concurrent.TimeUnit

object ServerAddress {
    fun normalize(input: String, debug: Boolean): String {
        val url = input.trim().toHttpUrlOrNull() ?: throw IllegalArgumentException("Enter a valid server URL.")
        require(url.username.isEmpty() && url.password.isEmpty() && url.query == null && url.fragment == null) {
            "Server URL cannot contain credentials, a query, or a fragment."
        }
        require(url.encodedPath == "/") { "Enter the server origin only, without /api/v1 or another path." }
        require(url.isHttps || (debug && url.host in setOf("localhost", "127.0.0.1", "10.0.2.2"))) {
            "HTTPS is required. Debug builds also allow HTTP localhost, 127.0.0.1, or emulator host 10.0.2.2."
        }
        return url.toString()
    }
}

/** Deliberately memory-only. No session, CSRF token or credential is written to disk. */
class MemoryCookieJar : CookieJar {
    private val cookies = mutableListOf<Cookie>()
    @Synchronized override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
        cookies.forEach { incoming ->
            this.cookies.removeAll { it.name == incoming.name && it.domain == incoming.domain && it.path == incoming.path }
            if (incoming.expiresAt > System.currentTimeMillis()) this.cookies.add(incoming)
        }
    }
    @Synchronized override fun loadForRequest(url: HttpUrl): List<Cookie> {
        cookies.removeAll { it.expiresAt <= System.currentTimeMillis() }
        return cookies.filter { it.matches(url) }
    }
    @Synchronized fun clear() = cookies.clear()
}

class SessionClient(origin: String) {
    val cookies = MemoryCookieJar()
    val http = OkHttpClient.Builder()
        .cookieJar(cookies)
        .followRedirects(false).followSslRedirects(false)
        .connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS)
        .callTimeout(40, TimeUnit.SECONDS)
        .addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder().header("Accept", "application/json").build())
        }.build()
    val api: NativeApi = Retrofit.Builder().baseUrl(origin + "api/v1/")
        .client(http).addConverterFactory(GsonConverterFactory.create()).build().create(NativeApi::class.java)
    fun clear() { cookies.clear() }
}
