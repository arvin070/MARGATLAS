package org.margatlas.capture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.margatlas.capture.core.CsvHeaders
import org.margatlas.capture.core.CsvWriter
import org.margatlas.capture.core.Hashing
import org.margatlas.capture.core.Ids
import org.margatlas.capture.core.ManifestAssembler
import org.margatlas.capture.core.MountGeometry
import org.margatlas.capture.core.RateMeter
import org.margatlas.capture.core.StationarityDetector
import org.margatlas.capture.core.StoragePolicy
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.sin

class CoreTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test fun ulidMatchesContractPattern() {
        repeat(500) { assertTrue(Ids.pattern("svy").matches(Ids.ulid("svy"))) }
        assertNotEquals(Ids.ulid("svy"), Ids.ulid("svy"))
    }

    @Test fun ulidIsTimeOrderedAndKnownEncoding() {
        val zero = ByteArray(10)
        assertEquals("svy_00000000000000000000000000", Ids.ulid("svy", 0, zero))
        assertTrue(Ids.ulid("run", 1000, zero) < Ids.ulid("run", 2000, zero))
        // Same layout as Python margatlas.contracts.common.new_id: ms=1 -> last of the 10 time chars = 1
        assertEquals("run_0000000001" + "0".repeat(16), Ids.ulid("run", 1, zero))
    }

    @Test(expected = IllegalArgumentException::class) fun unknownPrefixRejected() {
        Ids.ulid("xyz")
    }

    @Test fun csvFormatsNullsBooleansAndRejectsReservedChars() {
        assertEquals("", CsvWriter.format(null))
        assertEquals("true", CsvWriter.format(true))
        assertEquals("", CsvWriter.format(Double.NaN))
        assertEquals("1.5", CsvWriter.format(1.5))
        assertEquals("a b", CsvWriter.sanitize("a,b"))
        try { CsvWriter.format("a,b"); error("should fail") } catch (_: IllegalArgumentException) {}
    }

    @Test fun csvWriterWritesHeaderAndRows() {
        val f = tmp.newFile("e.csv")
        CsvWriter(f, CsvHeaders.EVENTS).use { it.write(5L, "recording_start", null) }
        assertEquals(listOf("t_mono_ns,event,detail", "5,recording_start,"), f.readLines())
    }

    @Test(expected = IllegalArgumentException::class) fun csvWriterRejectsWrongArity() {
        CsvWriter(tmp.newFile("x.csv"), CsvHeaders.EVENTS).use { it.write(1L, "x") }
    }

    @Test fun sha256KnownValue() {
        val f = tmp.newFile("h.txt").apply { writeText("abc") }
        assertEquals("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", Hashing.sha256(f))
    }

    @Test fun mountGeometryLevelLandscapeCamera() {
        // landscape (rotation 90, device top to the left): gravity on +x, camera horizontal -> pitch 0, roll 0
        val a = MountGeometry.fromGravity(9.81, 0.0, 0.0, 90)!!
        assertEquals(0.0, a.pitchDeg, 1e-6)
        assertEquals(0.0, a.rollDeg, 1e-6)
    }

    @Test fun mountGeometryPitchDown10Degrees() {
        val t = Math.toRadians(10.0)
        // camera tilted down: optical axis (-z) points below horizon -> up vector gains +z component
        val a = MountGeometry.fromGravity(9.81 * cos(t), 0.0, 9.81 * sin(t), 90)!!
        assertEquals(-10.0, a.pitchDeg, 1e-6)
        assertEquals(0.0, a.rollDeg, 1e-6)
    }

    @Test fun mountGeometryRoll() {
        val t = Math.toRadians(5.0)
        val a = MountGeometry.fromGravity(9.81 * cos(t), -9.81 * sin(t), 0.0, 90)!!
        assertEquals(5.0, a.rollDeg, 1e-6)
        val b = MountGeometry.fromGravity(-9.81 * cos(t), 9.81 * sin(t), 0.0, 270)!!
        assertEquals(5.0, b.rollDeg, 1e-6)
    }

    @Test fun mountGeometryRejectsNonGravity() {
        assertNull(MountGeometry.fromGravity(20.0, 0.0, 0.0, 90))
        assertNull(MountGeometry.fromGravity(9.81, 0.0, 0.0, 45))
        assertFalse(MountGeometry.withinContract(60.0))
    }

    @Test fun stationarityDecisions() {
        val d = StationarityDetector()
        assertNull(d.isStationary())
        var t = 0L
        repeat(250) { d.addAccel(t, 9.81, 0.0, 0.0); d.addGyro(t, 0.001, 0.0, 0.0); t += 10_000_000 }
        assertEquals(true, d.isStationary())
        val m = StationarityDetector()
        t = 0
        repeat(250) { i -> m.addAccel(t, 9.81 + if (i % 2 == 0) 1.5 else -1.5, 0.0, 0.0); m.addGyro(t, 0.0, 0.0, 0.0); t += 10_000_000 }
        assertEquals(false, m.isStationary())
        val turning = StationarityDetector()
        t = 0
        repeat(250) { turning.addAccel(t, 9.81, 0.0, 0.0); turning.addGyro(t, 0.0, 0.0, 0.3); t += 10_000_000 }
        assertEquals(false, turning.isStationary())
    }

    @Test fun rateMeterMeasuresActualRate() {
        val r = RateMeter()
        assertNull(r.rateHz())
        var t = 0L
        repeat(101) { r.add(t); t += 10_400_000 } // 96.15 Hz actual
        assertTrue(abs(r.rateHz()!! - 96.15) < 0.01)
    }

    @Test fun storagePolicy() {
        assertFalse(StoragePolicy.canStart(1L shl 30))
        assertTrue(StoragePolicy.canStart(3L shl 30))
        assertTrue(StoragePolicy.mustStop(100L shl 20))
        assertEquals(0L, StoragePolicy.estimatedMinutes(0))
    }

    @Test fun firstAnchorAtOrAfter() {
        val f = tmp.newFile("a.csv").apply { writeText("frame_number,t_sensor_ns,exposure_ns,rolling_shutter_skew_ns\n1,100,,\n2,133,,\n3,166,,\n") }
        assertEquals(133L, org.margatlas.capture.core.Anchors.firstAtOrAfter(f, 101))
        assertEquals(100L, org.margatlas.capture.core.Anchors.firstAtOrAfter(f, 0))
        assertNull(org.margatlas.capture.core.Anchors.firstAtOrAfter(f, 500))
    }

    @Test fun tornLineTrimmed() {
        val f = tmp.newFile("g.csv").apply { writeText("h1,h2\n1,2\n3,") }
        assertEquals(2, ManifestAssembler.trimTornLine(f))
        assertEquals("h1,h2\n1,2\n", f.readText())
        assertEquals(0, ManifestAssembler.trimTornLine(f))
    }
}
