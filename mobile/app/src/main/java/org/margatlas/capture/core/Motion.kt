package org.margatlas.capture.core

import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.sqrt

/**
 * Stationarity from a sliding window of IMU magnitudes. "Stationary" means: accelerometer magnitude
 * standard deviation and mean gyroscope magnitude below thresholds over the whole window.
 * Used for preflight (start only when still) and to challenge a stop request while moving.
 */
class StationarityDetector(
    private val windowNs: Long = 2_000_000_000L,
    private val maxAccelStd: Double = 0.35, // m/s^2 (engine idle vibration on a two-wheeler can be ~0.2)
    private val maxGyroMean: Double = 0.08, // rad/s
) {
    private val acc = ArrayDeque<Pair<Long, Double>>()
    private val gyr = ArrayDeque<Pair<Long, Double>>()

    @Synchronized
    fun addAccel(tNs: Long, x: Double, y: Double, z: Double) = push(acc, tNs, sqrt(x * x + y * y + z * z))

    @Synchronized
    fun addGyro(tNs: Long, x: Double, y: Double, z: Double) = push(gyr, tNs, sqrt(x * x + y * y + z * z))

    private fun push(q: ArrayDeque<Pair<Long, Double>>, t: Long, v: Double) {
        q.addLast(t to v)
        while (q.isNotEmpty() && t - q.first().first > windowNs) q.removeFirst()
    }

    /** null = not enough data to decide (window not yet filled). */
    @Synchronized
    fun isStationary(): Boolean? {
        if (!covers(acc)) return null
        val a = acc.map { it.second }
        val mean = a.average()
        val std = sqrt(a.sumOf { (it - mean) * (it - mean) } / a.size)
        if (std > maxAccelStd) return false
        if (gyr.isEmpty()) return true // gyroscope absent: decide on accelerometer only (flagged elsewhere)
        if (!covers(gyr)) return null
        return gyr.map { it.second }.average() <= maxGyroMean
    }

    private fun covers(q: ArrayDeque<Pair<Long, Double>>) =
        q.size >= 10 && q.last().first - q.first().first >= windowNs * 8 / 10

    @Synchronized
    fun latestGravity(): Double? = acc.lastOrNull()?.second
}

/** Counts samples to report measured (not requested) rates. */
class RateMeter {
    private var first = -1L
    private var last = -1L
    var count = 0L
        private set

    @Synchronized
    fun add(tNs: Long) {
        if (first < 0) first = tNs
        last = tNs
        count++
    }

    @Synchronized
    fun rateHz(): Double? = if (count > 1 && last > first) (count - 1) * 1e9 / (last - first) else null
}

/**
 * Camera pitch/roll from the gravity vector measured while stationary.
 * Device frame: Android sensor frame (x right, y up, z out of screen). The rear camera looks along -z.
 * At rest the accelerometer reads +g pointing UP. Pitch = elevation of the optical axis (+ = nose up).
 * Roll = rotation of the image "up" direction away from world up, for the given display rotation.
 */
object MountGeometry {
    data class Angles(val pitchDeg: Double, val rollDeg: Double)

    /** displayRotationDeg: 0 (portrait), 90 (landscape, device top to the left), 270 (top to the right). */
    fun fromGravity(ax: Double, ay: Double, az: Double, displayRotationDeg: Int): Angles? {
        val n = sqrt(ax * ax + ay * ay + az * az)
        if (n < 7.0 || n > 12.5) return null // not at rest / not gravity-dominated
        val ux = ax / n
        val uy = ay / n
        val uz = az / n
        val pitch = Math.toDegrees(asin((-uz).coerceIn(-1.0, 1.0)))
        // screen up / right axes in device coordinates for each display rotation
        val (upX, upY, rightX, rightY) = when (displayRotationDeg) {
            0 -> listOf(0.0, 1.0, 1.0, 0.0)
            90 -> listOf(1.0, 0.0, 0.0, -1.0)
            180 -> listOf(0.0, -1.0, -1.0, 0.0)
            270 -> listOf(-1.0, 0.0, 0.0, 1.0)
            else -> return null
        }
        val compUp = ux * upX + uy * upY
        val compRight = ux * rightX + uy * rightY
        val roll = Math.toDegrees(atan2(compRight, compUp))
        return Angles(pitch, roll)
    }

    /** Contract limits are ±45°; outside that the angle is reported as null (unknown). */
    fun withinContract(a: Double) = a in -45.0..45.0
}
