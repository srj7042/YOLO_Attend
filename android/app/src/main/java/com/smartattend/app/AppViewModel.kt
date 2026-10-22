package com.smartattend.app

import android.app.Application
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.smartattend.app.api.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import retrofit2.HttpException
import java.io.IOException

private val android.content.Context.settings by preferencesDataStore("native_settings")
data class AppState(
    val ready: Boolean = false, val server: String = "", val theme: String = "system",
    val user: User? = null, val dashboard: Dashboard? = null,
    val busy: Boolean = false, val error: String? = null, val notice: String? = null
)

class AppViewModel(application: Application) : AndroidViewModel(application) {
    private val settings = application.settings
    private val serverKey = stringPreferencesKey("server")
    private val themeKey = stringPreferencesKey("theme")
    private val mutable = MutableStateFlow(AppState())
    val state = mutable.asStateFlow()
    private var client: SessionClient? = null
    private var csrf: String? = null

    init {
        viewModelScope.launch {
            try {
                val prefs = settings.data.first()
                val raw = prefs[serverKey] ?: BuildConfig.SERVER_URL
                val server = if (raw.isBlank()) "" else ServerAddress.normalize(raw, BuildConfig.DEBUG)
                mutable.update { it.copy(ready = true, server = server, theme = prefs[themeKey] ?: "system") }
                if (server.isNotEmpty()) { client = SessionClient(server); refresh() }
            } catch (_: Exception) {
                mutable.update { it.copy(ready = true, error = "Could not load settings. Configure your server again.") }
            }
        }
    }

    private fun operation(block: suspend () -> Unit) {
        if (mutable.value.busy) return
        mutable.update { it.copy(busy = true, error = null, notice = null) }
        viewModelScope.launch {
            try { block() }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                if (e is HttpException && e.code() == 401) clearSession()
                mutable.update { it.copy(error = when (e) {
                    is HttpException -> when (e.code()) {
                        401 -> "Sign-in failed or your session expired. Check your credentials and account approval."
                        403 -> "Request denied. Check your account permissions, or sign in again to renew the security token."
                        409 -> "That username or email is already registered."
                        400, 422 -> "The server rejected these details. Check all fields and try again."
                        429 -> "Too many requests. Please wait before trying again."
                        in 300..399 -> "Server returned a web redirect. Check the native API deployment and server URL."
                        else -> "Server request failed (${e.code()}). Try again later."
                    }
                    is IOException -> "Unable to reach the server securely. Check the URL, connection, and server availability."
                    is IllegalArgumentException -> e.message ?: "Invalid input."
                    else -> "The server response could not be read. Check that the native API is deployed."
                }) }
            } finally { mutable.update { it.copy(busy = false) } }
        }
    }
    private fun clearSession() {
        client?.clear(); csrf = null
        mutable.update { it.copy(user = null, dashboard = null) }
    }
    private suspend fun bootstrap(): Session {
        val response = requireNotNull(client).api.session()
        require(response.csrf_token.isNotBlank()) { "Server did not provide a CSRF token." }
        csrf = response.csrf_token
        mutable.update { it.copy(user = response.user) }
        return response
    }
    fun configure(raw: String) = operation {
        val server = ServerAddress.normalize(raw, BuildConfig.DEBUG)
        clearSession()
        settings.edit { it[serverKey] = server }
        client = SessionClient(server)
        mutable.update { it.copy(server = server) }
        bootstrap()
    }
    fun refresh() = operation {
        if (bootstrap().user != null) {
            val dashboard = requireNotNull(client).api.dashboard()
            mutable.update { it.copy(dashboard = dashboard) }
        } else mutable.update { it.copy(dashboard = null) }
    }
    fun login(identifier: String, password: String) = operation {
        require(identifier.isNotBlank() && password.isNotEmpty()) { "Enter your identifier and password." }
        bootstrap()
        val response = requireNotNull(client).api.login(requireNotNull(csrf), Login(identifier.trim(), password))
        require(response.user != null && response.csrf_token.isNotBlank()) { "The server did not establish a session." }
        csrf = response.csrf_token
        mutable.update { it.copy(user = response.user) }
        val dashboard = requireNotNull(client).api.dashboard()
        mutable.update { it.copy(dashboard = dashboard) }
    }
    fun register(name: String, username: String, email: String, password: String) = operation {
        require(name.isNotBlank() && username.isNotBlank() && email.isNotBlank() && password.isNotEmpty()) { "Complete all registration fields." }
        bootstrap()
        requireNotNull(client).api.register(requireNotNull(csrf), Registration(name.trim(), username.trim(), email.trim(), password))
        mutable.update { it.copy(notice = "Registration received. Your teacher account requires approval before sign-in.") }
    }
    fun logout() = operation {
        try {
            bootstrap()
            requireNotNull(client).api.logout(requireNotNull(csrf))
        } finally { clearSession() }
    }
    fun setTheme(theme: String) = operation {
        require(theme in setOf("system", "light", "dark"))
        settings.edit { it[themeKey] = theme }
        mutable.update { it.copy(theme = theme) }
    }
    override fun onCleared() { client?.clear(); super.onCleared() }
}
