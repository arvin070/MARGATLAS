package org.margatlas.capture

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.margatlas.capture.core.CsvHeaders
import org.margatlas.capture.core.CsvWriter
import org.margatlas.capture.core.DeviceInfo
import org.margatlas.capture.core.Ids
import org.margatlas.capture.core.ManifestAssembler
import org.margatlas.capture.core.Mount
import org.margatlas.capture.core.PackageFinalizer
import org.margatlas.capture.core.SessionDraft
import org.margatlas.capture.core.SyntheticInfo
import java.io.File
import kotlin.math.cos
import kotlin.math.sin

/**
 * Writes a SYNTHETIC package with the app's own writer classes (CsvWriter, ManifestAssembler,
 * PackageFinalizer) to app/build/test-packages/. scripts/check_mobile.sh then validates it with the Python
 * validator, proving the Kotlin output matches the M01 contract. Values are synthetic, labelled as such.
 */
class PackageRoundTripTest {
    private val outRoot = File(System.getProperty("user.dir"), "build/test-packages").apply { mkdirs() }

    private fun draft(id: String, startedUtc: String) = SessionDraft(
        surveyId = id, dataStatus = "synthetic",
        synthetic = SyntheticInfo("org.margatlas.capture.PackageRoundTripTest", "0.2.0", 42),
        device = DeviceInfo("SYNTHETIC", "JVM-UNIT-TEST", null, "org.margatlas.capture/0.2.0", "unknown"),
        mount = Mount("two_wheeler", "handlebar_clamp", true, 1.05, "measured_tape", null, "landscape", -8.5, 1.2, "imu_gravity_at_rest"),
        calibrationId = null, operatorId = "OP-TEST", startedUtc = startedUtc, notes = "unit-test package",
    )

    @Test fun writesValidPackageShape() {
        val id = Ids.ulid("svy", 1_768_451_400_000L, ByteArray(10) { 7 })
        val dir = File(outRoot, "roundtrip_$id").apply { deleteRecursively(); mkdirs() }
        val t0 = 9_000_000_000_000L
        CsvWriter(File(dir, "events.csv"), CsvHeaders.EVENTS).use { e ->
            e.write(t0 - 500_000_000, "preflight_passed", "perm=PASS")
            e.write(t0, "recording_start", null)
            e.write(t0 + 30_000_000_000, "recording_stop", "operator_stop_stationary")
        }
        CsvWriter(File(dir, "gnss.csv"), CsvHeaders.GNSS).use { g ->
            for (i in 0..30) {
                val v = if (i < 5 || i > 25) 0.0 else 6.0
                g.write(t0 + i * 1_000_000_000L, 1_768_451_400_000L + i * 1000L, 13.0 + i * 3.8e-5, 80.2 + i * 3.8e-5, -80.0,
                    3.5, 6.0, v, 0.3, if (v > 0) 45.0 else null, if (v > 0) 4.0 else null, "gps", false)
            }
        }
        CsvWriter(File(dir, "imu.csv"), CsvHeaders.IMU).use { w ->
            for (i in 0 until 3000) {
                val t = t0 + i * 10_000_000L
                w.write(t, "accelerometer", 9.7 + 0.05 * sin(i * 0.3), 0.1, 0.4 * cos(i * 0.1), 3)
                w.write(t + 1_000_000, "gyroscope", 0.002, -0.001, 0.003, 3)
            }
        }
        val m = ManifestAssembler.assemble(draft(id, "2026-01-15T04:30:00Z"), dir, "2026-01-15T04:30:31Z", "complete",
            mapOf("gnss" to 1.0, "accelerometer" to 100.0, "gyroscope" to 100.0), emptyList(), emptyList(), "2026-01-15T04:31:00Z")
        val mf = PackageFinalizer.writeManifest(dir, m)
        val obj = Json.parseToJsonElement(mf.readText()).jsonObject
        assertEquals("synthetic", obj["data_status"]!!.jsonPrimitive.content)
        assertEquals(3, m.files.size)
        assertTrue(m.files.all { it.sha256.length == 64 })
        assertTrue(!File(dir, "manifest.json.tmp").exists())
    }

    @Test fun recoveredPartialPackage() {
        val id = Ids.ulid("svy", 1_768_451_500_000L, ByteArray(10) { 9 })
        val dir = File(outRoot, "partial_$id").apply { deleteRecursively(); mkdirs() }
        val t0 = 9_100_000_000_000L
        CsvWriter(File(dir, "events.csv"), CsvHeaders.EVENTS).use { e -> e.write(t0, "recording_start", null) }
        CsvWriter(File(dir, "gnss.csv"), CsvHeaders.GNSS).use { g ->
            g.write(t0 + 1_000_000_000, 1_768_451_501_000L, 13.0, 80.2, null, 4.0, null, 0.0, null, null, null, "gps", false)
        }
        File(dir, "imu.csv").writeText(CsvHeaders.IMU.joinToString(",") + "\n${t0},accelerometer,9.8,0.0,0.1,3\n${t0 + 10_000_000},accel")
        val cut = ManifestAssembler.trimTornLine(File(dir, "imu.csv"))
        assertTrue(cut > 0)
        val m = ManifestAssembler.assemble(draft(id, "2026-01-15T04:31:40Z"), dir, "2026-01-15T04:31:50Z", "partial_error",
            emptyMap(), emptyList(), listOf("recovered after app termination", "removed torn final line of imu.csv ($cut bytes)"), "2026-01-15T04:40:00Z")
        PackageFinalizer.writeManifest(dir, m)
        assertEquals("partial_error", m.capture.sessionState)
    }
}
