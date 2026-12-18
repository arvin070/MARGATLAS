package org.margatlas.capture

import android.net.Uri
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.margatlas.capture.data.SessionStatus
import org.margatlas.capture.session.Check
import org.margatlas.capture.session.MountInput
import org.margatlas.capture.session.Phase
import org.margatlas.capture.session.Preflight
import org.margatlas.capture.session.SessionController
import org.margatlas.capture.ui.MainActivity
import java.io.File
import java.util.zip.ZipFile

/**
 * Emulator/device test of lifecycle handling. On an emulator every package is labelled SYNTHETIC
 * (simulated sensors), so nothing produced here can be mistaken for field data.
 */
@RunWith(AndroidJUnit4::class)
class CaptureLifecycleTest {
    private val app get() = ApplicationProvider.getApplicationContext<App>()
    private val pkg = "org.margatlas.capture"
    private fun shell(cmd: String) = InstrumentationRegistry.getInstrumentation().uiAutomation.executeShellCommand(cmd).close()

    @Test fun preflightRequiresMountConfirmationAndValidHeight() {
        val pf = app.controller.preflight(MountInput(securedHandsFreeConfirmed = false, heightM = 12.0), 90)
        assertEquals(Check.FAIL, pf.items.first { it.key == "mount" }.check)
        assertEquals(Check.FAIL, pf.items.first { it.key == "height" }.check)
        assertFalse(pf.canStart)
    }

    @Test fun recordsVideoWithCameraAnchorsAndStops() {
        grantAll()
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            val c = app.controller
            val bound = java.util.concurrent.CountDownLatch(1)
            var ok = false
            scenario.onActivity { act -> c.bindCamera(act, null, android.view.Surface.ROTATION_90) { ok = it; bound.countDown() } }
            assertTrue("camera bind timed out", bound.await(20, java.util.concurrent.TimeUnit.SECONDS))
            org.junit.Assume.assumeTrue("no usable rear camera on this device/emulator", ok)
            val id = runBlocking { c.start(MountInput(securedHandsFreeConfirmed = true, heightM = 1.0), 90, Preflight(emptyList())) }.getOrThrow()
            Thread.sleep(6000)
            // stop without the motion challenge path: call stop() directly as the activity would on a stationary stop
            runBlocking { c.stop("complete", "instrumented_test_stop") }
            val s = runBlocking { app.db.sessions().get(id) }!!
            assertEquals(SessionStatus.FINALIZED, s.status)
            val dir = File(s.dirPath)
            val manifest = File(dir, "manifest.json").readText()
            assertTrue("video segment missing: ${s.note}", manifest.contains("\"video_path\": \"video/seg_000.mp4\""))
            assertTrue(manifest.contains("\"method\": \"anchor_offset_estimate\"") || manifest.contains("\"method\": \"recording_event_only\""))
            assertTrue(File(dir, "video/seg_000.mp4").length() > 0)
            assertTrue(File(dir, "video/seg_000_camera_ts.csv").readLines().size > 30)
            File(app.getExternalFilesDir(null), "last_video_survey.txt").writeText(id)
        }
    }

    private fun grantAll() {
        shell("pm grant $pkg android.permission.CAMERA")
        shell("pm grant $pkg android.permission.ACCESS_FINE_LOCATION")
        shell("pm grant $pkg android.permission.ACCESS_COARSE_LOCATION")
    }

    @Test fun interruptionFinalisesPartialPackageAndExports() {
        shell("pm grant $pkg android.permission.CAMERA")
        shell("pm grant $pkg android.permission.ACCESS_FINE_LOCATION")
        shell("pm grant $pkg android.permission.ACCESS_COARSE_LOCATION")
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            val c = app.controller
            // Preflight bypassed on purpose (an emulator has no stationary IMU/GNSS fix guarantees).
            val id = runBlocking { c.start(MountInput(securedHandsFreeConfirmed = true, heightM = 1.0), 90, Preflight(emptyList())) }.getOrThrow()
            Thread.sleep(3000)
            assertEquals(Phase.RECORDING, c.state.value.phase)
            scenario.moveToState(Lifecycle.State.CREATED) // onStop -> interruption
            val deadline = System.currentTimeMillis() + 30_000
            while (c.state.value.phase != Phase.IDLE && System.currentTimeMillis() < deadline) Thread.sleep(200)
            assertEquals(Phase.IDLE, c.state.value.phase)
            val s = runBlocking { app.db.sessions().get(id) }
            assertNotNull(s)
            assertEquals(SessionStatus.FINALIZED, s!!.status)
            assertEquals("partial_interrupted", s.sessionState)
            val dir = File(s.dirPath)
            val manifest = File(dir, "manifest.json").readText()
            assertTrue(manifest.contains("\"session_state\": \"partial_interrupted\""))
            if (SessionController.isEmulator()) assertTrue(manifest.contains("\"data_status\": \"synthetic\""))
            val events = File(dir, "events.csv").readLines()
            assertTrue(events.any { it.contains(",recording_stop,activity_stopped") })
            // export to a local file URI and check the archive layout
            val zip = File(app.cacheDir, "$id.zip")
            val bytes = runBlocking { c.export(id, Uri.fromFile(zip)) }.getOrThrow()
            assertTrue(bytes > 0)
            ZipFile(zip).use { z -> assertNotNull(z.getEntry("$id/manifest.json")); assertNotNull(z.getEntry("$id/gnss.csv")) }
            // leave a marker for scripts/check_mobile.sh to pull and validate with the Python validator
            File(app.getExternalFilesDir(null), "last_test_survey.txt").writeText(id)
        }
    }
}
