package org.margatlas.capture.ui

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.view.Surface
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import org.margatlas.capture.App
import org.margatlas.capture.session.Phase

class MainActivity : ComponentActivity() {
    private val app get() = application as App
    private var pendingExportId: String? = null
    var permissionDeniedPermanently = false
        private set

    private val permLauncher = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { res ->
        if (res.values.all { it }) app.controller.startSensors()
        else permissionDeniedPermanently = PERMS.any { !shouldShowRequestPermissionRationale(it) && res[it] == false }
    }

    private val exportLauncher = registerForActivityResult(ActivityResultContracts.CreateDocument("application/zip")) { uri: Uri? ->
        val id = pendingExportId ?: return@registerForActivityResult
        pendingExportId = null
        if (uri != null) lifecycleScope.launch { exportResult = app.controller.export(id, uri).fold({ "Exported ${it / 1_048_576} MiB" }, { "Export failed: ${it.message}" }) }
    }

    var exportResult: String? by mutableStateOf(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        lifecycleScope.launch { app.controller.recoverUnfinished() }
        setContent { CaptureApp(this, app) }
    }

    override fun onStart() {
        super.onStart()
        if (app.controller.hasPermissions()) app.controller.startSensors()
    }

    override fun onStop() {
        super.onStop()
        // Recording is foreground-only: leaving the screen ends the session as a partial package.
        if (app.controller.state.value.phase == Phase.RECORDING && !isChangingConfigurations) {
            app.controller.interrupt("activity_stopped_app_backgrounded_or_screen_off")
        }
    }

    override fun onDestroy() {
        if (isFinishing) app.controller.shutdown()
        super.onDestroy()
    }

    fun requestPermissions() = permLauncher.launch(PERMS)

    fun openAppSettings() = startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null)))

    fun export(surveyId: String) {
        pendingExportId = surveyId
        exportLauncher.launch("$surveyId.zip")
    }

    @Suppress("DEPRECATION")
    fun displayRotationDeg(): Int = when ((display ?: windowManager.defaultDisplay).rotation) {
        Surface.ROTATION_90 -> 90
        Surface.ROTATION_180 -> 180
        Surface.ROTATION_270 -> 270
        else -> 0
    }

    @Suppress("DEPRECATION")
    fun displayRotationConst(): Int = (display ?: windowManager.defaultDisplay).rotation

    companion object {
        val PERMS = arrayOf(Manifest.permission.CAMERA, Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
    }
}
