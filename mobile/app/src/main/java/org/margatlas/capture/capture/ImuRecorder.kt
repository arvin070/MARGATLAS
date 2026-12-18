package org.margatlas.capture.capture

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Handler
import android.os.HandlerThread
import org.margatlas.capture.core.CsvWriter
import org.margatlas.capture.core.RateMeter
import org.margatlas.capture.core.StationarityDetector

/**
 * Accelerometer (m/s^2) and gyroscope (rad/s) in the Android device frame, requested at 100 Hz
 * (10 000 µs). Android treats the period as a hint; the actual rate is measured and recorded.
 * Values are written unmodified (no gravity removal, no bias correction).
 */
class ImuRecorder(context: Context, val stationarity: StationarityDetector) : SensorEventListener {
    private val sm = context.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    val accel: Sensor? = sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
    val gyro: Sensor? = sm.getDefaultSensor(Sensor.TYPE_GYROSCOPE)
    private val thread = HandlerThread("imu").apply { start() }
    private val handler = Handler(thread.looper)
    @Volatile private var writer: CsvWriter? = null
    private val lastT = LongArray(2) { -1L }
    @Volatile var accelRate = RateMeter()
        private set
    @Volatile var gyroRate = RateMeter()
        private set
    @Volatile var lastAccel: FloatArray? = null
        private set

    fun start() {
        accel?.let { sm.registerListener(this, it, PERIOD_US, handler) }
        gyro?.let { sm.registerListener(this, it, PERIOD_US, handler) }
    }

    fun attach(w: CsvWriter) = handler.post {
        lastT.fill(-1L)
        accelRate = RateMeter()
        gyroRate = RateMeter()
        writer = w
    }

    fun detach() {
        val latch = java.util.concurrent.CountDownLatch(1)
        handler.post { writer = null; latch.countDown() }
        latch.await(2, java.util.concurrent.TimeUnit.SECONDS)
    }

    fun stop() {
        sm.unregisterListener(this)
        thread.quitSafely()
    }

    override fun onSensorChanged(e: SensorEvent) {
        val (name, idx, meter) = when (e.sensor.type) {
            Sensor.TYPE_ACCELEROMETER -> Triple("accelerometer", 0, accelRate)
            Sensor.TYPE_GYROSCOPE -> Triple("gyroscope", 1, gyroRate)
            else -> return
        }
        val x = e.values[0].toDouble()
        val y = e.values[1].toDouble()
        val z = e.values[2].toDouble()
        if (idx == 0) {
            stationarity.addAccel(e.timestamp, x, y, z)
            lastAccel = e.values.copyOf(3)
        } else {
            stationarity.addGyro(e.timestamp, x, y, z)
        }
        val w = writer ?: return
        if (e.timestamp < lastT[idx]) return // never write backwards time
        lastT[idx] = e.timestamp
        meter.add(e.timestamp)
        w.write(e.timestamp, name, x, y, z, e.accuracy.coerceIn(0, 3))
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit

    companion object {
        const val PERIOD_US = 10_000
    }
}
