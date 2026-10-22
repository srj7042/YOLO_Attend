package com.smartattend.app.api

import com.google.gson.JsonElement
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.POST

data class User(val id: Int, val name: String, val role: String, val username: String)
data class Session(val user: User?, val csrf_token: String)
data class Login(val identifier: String, val password: String)
data class Registration(val name: String, val username: String, val email: String, val password: String)
data class Message(val message: String?)
data class Metric(val label: String, val value: JsonElement?)
data class DashboardRow(val title: String, val subtitle: String?, val status: String?)
data class DashboardSection(val title: String, val rows: List<DashboardRow>)
data class Dashboard(val role: String, val title: String, val metrics: List<Metric>, val sections: List<DashboardSection>)

interface NativeApi {
    @GET("auth/session") suspend fun session(): Session
    @POST("auth/login") suspend fun login(@Header("X-CSRFToken") csrf: String, @Body body: Login): Session
    @POST("auth/logout") suspend fun logout(@Header("X-CSRFToken") csrf: String): Message
    @POST("auth/register") suspend fun register(@Header("X-CSRFToken") csrf: String, @Body body: Registration): Message
    @GET("dashboard") suspend fun dashboard(): Dashboard
}
