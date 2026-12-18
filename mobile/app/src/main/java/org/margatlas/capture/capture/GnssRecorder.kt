package org.margatlas.capture.capture

import android.annotation.SuppressLint
import android.content.Context
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import org.margatlas.capture.core.CsvWriter
import org.margatlas.capture.core.RateMeter

/** Live GNSS state shown in preflight / recording UI. */
data class GnssStatus(
    val hasFix: Boolean,
    val fixAgeS: Double?,
    val hAccM: Double?,
    val speedMps: Double?,
    val isMock: Boolean,
    val providerEnabled: Boolean,
)

/**
 * Raw GNSS fixes from LocationManager.GPS_PROVIDER (not fused: fused output may mix network
 * positions). Every fix is written as-is; nothing is filtered or smoothed on the phone.
 */
class GnssRecorder(context: Context, private val onEvent: (String, String?) -> Unit) {
    private val lm = context.getSystemService(Context.LOCATION_SERVICE) as LocationManager
    private val thread = HandlerThread("gnss").apply { start() }
    private val handler = Handler(thread.looper)
    @Volatile private var writer: CsvWriter? = null
    @Volatile private var last: Location? = null
    @Volatile private var lastRxNs = 0L
    private var lastWrittenT = -1L
    private var lost = false
    @Volatile var rate = RateMeter()
        private set
    var mockFixes = 0L
        private set

    private val listener = LocationListener { loc -> onFix(loc) }

    private val watchdog = object : Runnable {
        override fun run() {
            val w = writer
            if (w != null) {
                val age = SystemClock.elapsedRealtimeNanos() - lastRxNs
                if (!lost && age > LOST_AFTER_NS) {
                    lost = true
                    onEvent("gnss_lost", "no fix for ${age / 1_000_000_000} s")
                }
            }
            handler.postDelayed(this, 1000)
        }
    }

    fun providerEnabled() = lm.isProviderEnabled(LocationManager.GPS_PROVIDER)

    @SuppressLint("MissingPermission") // caller checks ACCESS_FINE_LOCATION before start()
    fun start() {
        lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 0L, 0f, listener, thread.looper)
        handler.post(watchdog)
    }

    fun attach(w: CsvWriter) {
        handler.post {
            lastWrittenT = -1L
            rate = RateMeter()
            mockFixes = 0
            lost = false
            lastRxNs = SystemClock.elapsedRealtimeNanos()
            writer = w
        }
    }

    /** Detach on the GNSS thread so no write races with close(). Blocks until done. */
    fun detach() = runOnThreadBlocking { writer = null }

    fun stop() {
        lm.removeUpdates(listener)
        handler.removeCallbacksAndMessages(null)
        thread.quitSafely()
    }

    fun status(): GnssStatus {
        val l = last
        val now = SystemClock.elapsedRealtimeNanos()
        val age = l?.let { (now - it.elapsedRealtimeNanos) / 1e9 }
        return GnssStatus(
            hasFix = l != null && age != null && age < 3.0,
            fixAgeS = age,
            hAccM = l?.takeIf { it.hasAccuracy() }?.accuracy?.toDouble(),
            speedMps = l?.takeIf { it.hasSpeed() }?.speed?.toDouble(),
            isMock = l?.let { isMock(it) } ?: false,
            providerEnabled = providerEnabled(),
        )
    }

    private fun onFix(loc: Location) {
        last = loc
        lastRxNs = SystemClock.elapsedRealtimeNanos()
        val w = writer ?: return
        val t = loc.elapsedRealtimeNanos
        if (t <= lastWrittenT) return // duplicate delivery; validator requires strictly increasing
        lastWrittenT = t
        if (lost) {
            lost = false
            onEvent("gnss_restored", null)
        }
        val mock = isMock(loc)
        if (mock) mockFixes++
        rate.add(t)
        w.write(
            t,
            loc.time,
            loc.latitude,
            loc.longitude,
            if (loc.hasAltitude()) loc.altitude else null,
            if (loc.hasAccuracy() && loc.accuracy > 0) loc.accuracy.toDouble() else null,
            if (loc.hasVerticalAccuracy() && loc.verticalAccuracyMeters > 0) loc.verticalAccuracyMeters.toDouble() else null,
            if (loc.hasSpeed()) loc.speed.toDouble().coerceAtLeast(0.0) else null,
            if (loc.hasSpeedAccuracy() && loc.speedAccuracyMetersPerSecond > 0) loc.speedAccuracyMetersPerSecond.toDouble() else null,
            if (loc.hasBearing()) (loc.bearing.toDouble() % 360.0) else null,
            if (loc.hasBearingAccuracy() && loc.bearingAccuracyDegrees > 0) loc.bearingAccuracyDegrees.toDouble() else null,
            "gps",
            mock,
        )
    }

    private fun runOnThreadBlocking(block: () -> Unit) {
        val latch = java.util.concurrent.CountDownLatch(1)
        if (!handler.post { block(); latch.countDown() }) block() else latch.await(2, java.util.concurrent.TimeUnit.SECONDS)
    }

    companion object {
        const val LOST_AFTER_NS = 5_000_000_000L

        @Suppress("DEPRECATION")
        fun isMock(l: Location): Boolean = if (Build.VERSION.SDK_INT >= 31) l.isMock else l.isFromMockProvider
    }
}
