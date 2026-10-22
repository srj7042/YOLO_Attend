package com.smartattend.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import coil.compose.AsyncImage
import com.smartattend.app.api.Dashboard
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { SmartAttendApp() }
    }
}

private val Navy = Color(0xFF0F204C)
private val Red = Color(0xFFE1251B)
private val Green = Color(0xFF2DA84F)
private val Gold = Color(0xFFF59E0B)

@Composable
private fun SmartAttendTheme(dark: Boolean, content: @Composable () -> Unit) {
    val colors = if (dark) darkColorScheme(
        primary = Color(0xFF3B82F6), onPrimary = Color.White,
        secondary = Green, tertiary = Gold, error = Red,
        background = Color(0xFF0B1120), onBackground = Color(0xFFF9FAFB),
        surface = Color(0xFF111827), onSurface = Color(0xFFF9FAFB),
        surfaceVariant = Color(0xFF1F2937), onSurfaceVariant = Color(0xFFE5E7EB),
        outline = Color(0xFF9CA3AF)
    ) else lightColorScheme(
        primary = Navy, onPrimary = Color.White, secondary = Color(0xFF1C3B78),
        tertiary = Green, error = Red,
        background = Color(0xFFF4F6F9), onBackground = Color(0xFF111827),
        surface = Color.White, onSurface = Color(0xFF111827),
        surfaceVariant = Color(0xFFFAFAFA), onSurfaceVariant = Color(0xFF374151),
        outline = Color(0xFF6B7280)
    )
    MaterialTheme(colorScheme = colors, shapes = Shapes(medium = RoundedCornerShape(16.dp)), content = content)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SmartAttendApp(model: AppViewModel = viewModel()) {
    val state by model.state.collectAsStateWithLifecycle()
    val dark = state.theme == "dark" || (state.theme == "system" && isSystemInDarkTheme())
    SmartAttendTheme(dark) {
        val nav = rememberNavController()
        val drawer = rememberDrawerState(DrawerValue.Closed)
        val scope = rememberCoroutineScope()
        LaunchedEffect(state.ready, state.user?.id, state.server) {
            if (state.ready) nav.navigate(if (state.server.isEmpty()) "settings" else if (state.user == null) "login" else "dashboard") {
                popUpTo(nav.graph.id) { inclusive = true }
                launchSingleTop = true
            }
        }
        ModalNavigationDrawer(drawerState = drawer, drawerContent = {
            ModalDrawerSheet(drawerContainerColor = if (dark) Color(0xFF030712) else Color(0xFF0C0F1A), drawerContentColor = Color.White) {
                Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    AsyncImage(model = R.drawable.ic_smartattend, contentDescription = null, modifier = Modifier.size(48.dp))
                    Text("SmartAttend", style = MaterialTheme.typography.headlineSmall)
                    Text(state.user?.let { "${it.name} · ${it.role}" } ?: "Attendance management", color = Color(0xFF94A3B8))
                    listOf((if (state.user == null) "login" else "dashboard") to (if (state.user == null) "Sign in" else "Dashboard"), "settings" to "Server & appearance").forEach { (route, label) ->
                        TextButton(onClick = { scope.launch { drawer.close() }; nav.navigate(route) { launchSingleTop = true } }) { Text(label, color = Color.White) }
                    }
                    if (state.user != null) TextButton(enabled = !state.busy, onClick = { scope.launch { drawer.close() }; model.logout() }) { Text("Sign out", color = Color.White) }
                }
            }
        }) {
            Scaffold(topBar = {
                TopAppBar(title = { Text("SmartAttend") }, navigationIcon = {
                    TextButton(onClick = { scope.launch { drawer.open() } }) { Text("Menu") }
                }, colors = TopAppBarDefaults.topAppBarColors(containerColor = Navy, titleContentColor = Color.White, navigationIconContentColor = Color.White))
            }) { padding ->
                Column(Modifier.fillMaxSize().padding(padding)) {
                    if (state.busy || !state.ready) LinearProgressIndicator(Modifier.fillMaxWidth())
                    state.error?.let { Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(16.dp)) }
                    state.notice?.let { Text(it, modifier = Modifier.padding(16.dp)) }
                    if (state.ready) NavHost(navController = nav, startDestination = "login", modifier = Modifier.weight(1f)) {
                        composable("settings") { SettingsScreen(state, model) }
                        composable("login") {
                            AuthScreen(state, false, model) { nav.navigate("register") }
                        }
                        composable("register") {
                            AuthScreen(state, true, model) { nav.navigate("login") { popUpTo("login") { inclusive = true } } }
                        }
                        composable("dashboard") {
                            if (state.user != null) DashboardScreen(state.dashboard, state.busy, model::refresh)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SettingsScreen(state: AppState, model: AppViewModel) {
    var url by rememberSaveable(state.server) { mutableStateOf(state.server) }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
        Text("Server & appearance", style = MaterialTheme.typography.headlineSmall)
        Text("Enter the HTTPS origin of your SmartAttend server. Changing servers signs you out locally.")
        OutlinedTextField(value = url, onValueChange = { url = it }, label = { Text("Server URL") }, placeholder = { Text("https://attendance.example.edu") }, singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), modifier = Modifier.fillMaxWidth())
        Button(enabled = !state.busy, onClick = { model.configure(url) }) { Text("Save and connect") }
        if (BuildConfig.DEBUG) Text("Local development: http://10.0.2.2:5000 for the Android emulator, or http://localhost:5000 with adb reverse.")
        Text("Appearance", style = MaterialTheme.typography.titleLarge)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf("system", "light", "dark").forEach { theme ->
                FilterChip(selected = state.theme == theme, enabled = !state.busy, onClick = { model.setTheme(theme) }, label = { Text(theme.replaceFirstChar { it.uppercase() }) })
            }
        }
        Text("Sessions are kept only in memory. Sign in again after the app process closes. Passwords are never saved.")
    }
}

@Composable
private fun AuthScreen(state: AppState, register: Boolean, model: AppViewModel, switchScreen: () -> Unit) {
    var identifier by rememberSaveable { mutableStateOf("") }
    // Password deliberately excluded from saved instance state.
    var password by remember { mutableStateOf("") }
    var name by rememberSaveable { mutableStateOf("") }
    var email by rememberSaveable { mutableStateOf("") }
    Column(Modifier.fillMaxSize().imePadding().verticalScroll(rememberScrollState()).padding(20.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        Text(if (register) "Teacher registration" else "Welcome back", style = MaterialTheme.typography.headlineMedium)
        Text(if (register) "Create an account for administrator approval." else "Sign in to your SmartAttend account.")
        if (register) {
            OutlinedTextField(name, { name = it }, label = { Text("Full name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(email, { email = it }, label = { Text("Email") }, singleLine = true, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email), modifier = Modifier.fillMaxWidth())
        }
        OutlinedTextField(identifier, { identifier = it }, label = { Text(if (register) "Username" else "Username, email, or student identifier") }, singleLine = true, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(password, { password = it }, label = { Text("Password") }, singleLine = true, visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth())
        Button(enabled = !state.busy && state.server.isNotEmpty(), modifier = Modifier.fillMaxWidth(), onClick = {
            if (register) model.register(name, identifier, email, password) else model.login(identifier, password)
            password = ""
        }) { Text(if (register) "Request teacher account" else "Sign in") }
        TextButton(onClick = switchScreen, enabled = !state.busy) { Text(if (register) "Back to sign in" else "Register as a teacher") }
        if (state.server.isEmpty()) Text("Open Menu → Server & appearance to configure a server.")
    }
}

@Composable
private fun DashboardScreen(dashboard: Dashboard?, busy: Boolean, refresh: () -> Unit) {
    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(14.dp), contentPadding = PaddingValues(vertical = 16.dp)) {
        item {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(dashboard?.title ?: "Dashboard", style = MaterialTheme.typography.headlineSmall, modifier = Modifier.weight(1f))
                TextButton(enabled = !busy, onClick = refresh) { Text("Refresh") }
            }
        }
        if (dashboard == null) item { Text(if (busy) "Loading your dashboard…" else "Dashboard unavailable. Refresh to retry.") }
        dashboard?.let { data ->
            items(data.metrics.chunked(2)) { pair ->
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    pair.forEach { metric ->
                        Card(Modifier.weight(1f), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text(metric.value?.let { if (it.isJsonPrimitive) it.asString else it.toString() } ?: "—", style = MaterialTheme.typography.headlineMedium, fontFamily = FontFamily.Monospace)
                                Text(metric.label, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                    if (pair.size == 1) Spacer(Modifier.weight(1f))
                }
            }
            data.sections.forEach { section ->
                item { Text(section.title, style = MaterialTheme.typography.titleLarge) }
                if (section.rows.isEmpty()) item { Text("No records to display.", color = MaterialTheme.colorScheme.onSurfaceVariant) }
                items(section.rows) { row ->
                    Card(Modifier.fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(row.title, style = MaterialTheme.typography.titleMedium)
                            row.subtitle?.takeIf { it.isNotBlank() }?.let { Text(it, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                            row.status?.takeIf { it.isNotBlank() }?.let { status ->
                                Text(status, color = when (status.lowercase()) { "approved", "present", "active", "verified" -> Green; "pending" -> Gold; "rejected", "absent", "inactive" -> Red; else -> MaterialTheme.colorScheme.onSurfaceVariant })
                            }
                        }
                    }
                }
            }
            if (data.metrics.isEmpty() && data.sections.isEmpty()) item { Text("No dashboard records are available for your account yet.") }
        }
    }
}
