package org.margatlas.capture.ui

import androidx.camera.view.PreviewView
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.margatlas.capture.App
import org.margatlas.capture.data.SessionEntity
import org.margatlas.capture.session.Check
import org.margatlas.capture.session.MountInput
import org.margatlas.capture.session.Phase
import org.margatlas.capture.session.Preflight

@Composable
fun CaptureApp(activity: MainActivity, app: App) {
    MaterialTheme(colorScheme = darkColorScheme()) {
        val state by app.controller.state.collectAsState()
        var screen by remember { mutableStateOf("sessions") }
        Box(Modifier.fillMaxSize().background(Color.Black)) {
            when {
                state.phase != Phase.IDLE -> RecordingScreen(app)
                screen == "preflight" -> PreflightScreen(activity, app) { screen = "sessions" }
                else -> SessionsScreen(activity, app) { screen = "preflight" }
            }
        }
    }
}

@Composable
private fun SessionsScreen(activity: MainActivity, app: App, onNew: () -> Unit) {
    val sessions by app.db.sessions().observeAll().collectAsState(initial = emptyList())
    val msg by app.controller.state.collectAsState()
    Column(Modifier.fillMaxSize().padding(16.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("MARGATLAS capture", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = Color.White, modifier = Modifier.weight(1f))
            Button(onClick = onNew) { Text("New survey (stationary setup)") }
        }
        (activity.exportResult ?: msg.message)?.let { Text(it, color = Color(0xFF9FD0FF), modifier = Modifier.padding(vertical = 6.dp)) }
        Text("Packages are stored offline in app storage: Android/data/org.margatlas.capture/files/surveys/", color = Color.Gray, fontSize = 12.sp)
        LazyColumn(Modifier.fillMaxSize().padding(top = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            items(sessions, key = { it.surveyId }) { s -> SessionRow(s) { activity.export(s.surveyId) } }
        }
    }
}

@Composable
private fun SessionRow(s: SessionEntity, onExport: () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(s.surveyId, fontWeight = FontWeight.SemiBold)
                Text("${s.startedUtc} · ${s.status}${s.sessionState?.let { " · $it" } ?: ""}" +
                    (s.durationS?.let { " · %.0f s".format(it) } ?: "") + (s.sizeBytes?.let { " · %.1f MiB".format(it / 1048576.0) } ?: ""), fontSize = 12.sp)
                s.note?.let { Text(it, fontSize = 11.sp, color = Color(0xFFFFC870)) }
            }
            OutlinedButton(onClick = onExport, enabled = s.status.name == "FINALIZED") { Text("Export .zip") }
        }
    }
}

@Composable
private fun PreflightScreen(activity: MainActivity, app: App, onBack: () -> Unit) {
    val c = app.controller
    val owner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    var mount by remember { mutableStateOf(MountInput()) }
    var heightText by remember { mutableStateOf("") }
    var pf by remember { mutableStateOf(Preflight(emptyList())) }
    var error by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        if (!c.hasPermissions()) activity.requestPermissions()
        while (true) {
            pf = c.preflight(mount, activity.displayRotationDeg())
            delay(500)
        }
    }
    Row(Modifier.fillMaxSize().padding(12.dp)) {
        Box(Modifier.weight(1f).fillMaxHeight()) {
            if (c.hasPermissions()) {
                AndroidView(factory = { ctx ->
                    PreviewView(ctx).also { pv -> c.bindCamera(owner, pv.surfaceProvider, activity.displayRotationConst()) { } }
                }, modifier = Modifier.fillMaxSize())
            } else {
                Column {
                    Text("Camera and precise location are required.", color = Color.White)
                    Button(onClick = { activity.requestPermissions() }) { Text("Grant permissions") }
                    if (activity.permissionDeniedPermanently) OutlinedButton(onClick = { activity.openAppSettings() }) { Text("Open app settings") }
                }
            }
        }
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState())) {
            Text("Set up while STOPPED. Do not touch the phone while riding.", color = Color(0xFFFFC870), fontWeight = FontWeight.Bold)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(checked = mount.securedHandsFreeConfirmed, onCheckedChange = { mount = mount.copy(securedHandsFreeConfirmed = it) })
                Text("Phone is secured in the mount; I will not handle it while moving", color = Color.White)
            }
            OutlinedTextField(heightText, { t ->
                heightText = t
                mount = mount.copy(heightM = t.replace(',', '.').toDoubleOrNull())
            }, label = { Text("Camera height above ground (m, tape) — blank = unknown") }, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal))
            Row {
                listOf("two_wheeler", "car", "other").forEach { v ->
                    OutlinedButton(onClick = { mount = mount.copy(vehicleClass = v) }, modifier = Modifier.padding(end = 4.dp),
                        colors = if (mount.vehicleClass == v) ButtonDefaults.outlinedButtonColors(containerColor = Color(0xFF234)) else ButtonDefaults.outlinedButtonColors()) { Text(v) }
                }
            }
            OutlinedTextField(mount.calibrationId ?: "", { mount = mount.copy(calibrationId = it.trim().ifEmpty { null }) }, label = { Text("Calibration ID (cal_…) optional") })
            OutlinedTextField(mount.operatorId ?: "", { mount = mount.copy(operatorId = it.trim().ifEmpty { null }) }, label = { Text("Operator code (pseudonymous) optional") })
            Spacer(Modifier.height(8.dp))
            pf.items.forEach { i ->
                val col = when (i.check) { Check.PASS -> Color(0xFF7CE38B); Check.WARN -> Color(0xFFFFC870); Check.FAIL -> Color(0xFFFF7B7B); Check.PENDING -> Color.LightGray }
                Text("${i.check.name.padEnd(7)} ${i.label}${if (i.detail.isNotEmpty()) " — ${i.detail}" else ""}", color = col, fontSize = 13.sp)
            }
            error?.let { Text(it, color = Color(0xFFFF7B7B)) }
            Row(Modifier.padding(top = 8.dp)) {
                OutlinedButton(onClick = onBack) { Text("Back") }
                Spacer(Modifier.width(8.dp))
                Button(onClick = {
                    scope.launch {
                        val now = c.preflight(mount, activity.displayRotationDeg())
                        c.start(mount, activity.displayRotationDeg(), now).onFailure { error = it.message }
                    }
                }, enabled = pf.canStart) { Text("START (vehicle stopped)") }
            }
        }
    }
}

@Composable
private fun RecordingScreen(app: App) {
    val st by app.controller.state.collectAsState()
    var elapsed by remember { mutableStateOf(0L) }
    LaunchedEffect(st.recordingStartedNs) {
        while (st.recordingStartedNs != null) {
            elapsed = (android.os.SystemClock.elapsedRealtimeNanos() - st.recordingStartedNs!!) / 1_000_000_000
            delay(500)
        }
    }
    // Minimal, glanceable screen: no interaction is needed while moving.
    Column(Modifier.fillMaxSize().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        if (st.phase == Phase.FINALIZING) {
            Text("Finalising package…", color = Color.White, fontSize = 28.sp)
            return@Column
        }
        Text("● REC  %02d:%02d".format(elapsed / 60, elapsed % 60), color = Color(0xFFFF5252), fontSize = 40.sp, fontWeight = FontWeight.Bold)
        Text(if (st.gnssOk) "GNSS OK" else "GNSS: no recent fix", color = if (st.gnssOk) Color(0xFF7CE38B) else Color(0xFFFFC870), fontSize = 20.sp)
        st.message?.let { Text(it, color = Color(0xFFFFC870), fontSize = 18.sp, modifier = Modifier.padding(12.dp)) }
        Spacer(Modifier.height(24.dp))
        Button(onClick = { app.controller.requestStop() }, colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF8B0000))) {
            Text("STOP — only after pulling over", fontSize = 18.sp)
        }
    }
}
