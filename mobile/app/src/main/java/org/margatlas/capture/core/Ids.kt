package org.margatlas.capture.core

import java.security.SecureRandom

/** IDs per docs/CONTRACTS.md §2: `<prefix>_` + 26 Crockford base32 chars (ULID layout). */
object Ids {
    private const val CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    private val random = SecureRandom()
    private val prefixes = setOf("svy", "cal", "vseg", "pose", "rseg", "wid", "det", "ast", "hzd", "evd", "rev", "run", "trk")

    fun pattern(prefix: String) = Regex("^${prefix}_[0-9A-HJKMNP-TV-Z]{26}$")

    /** 48-bit millisecond timestamp + 80 random bits, encoded big-endian into 26 chars. */
    fun ulid(prefix: String, epochMs: Long = System.currentTimeMillis(), rnd: ByteArray? = null): String {
        require(prefix in prefixes) { "unknown id prefix '$prefix'" }
        val bytes = ByteArray(16)
        for (i in 0 until 6) bytes[i] = (epochMs ushr (8 * (5 - i))).toByte()
        val r = rnd ?: ByteArray(10).also { random.nextBytes(it) }
        require(r.size == 10)
        System.arraycopy(r, 0, bytes, 6, 10)
        return "${prefix}_" + encode(bytes)
    }

    /** Encode 128 bits into 26 base32 chars (top 2 bits of the 130-bit field are zero). */
    internal fun encode(bytes: ByteArray): String {
        var value = java.math.BigInteger(1, bytes)
        val out = CharArray(26)
        val mask = java.math.BigInteger.valueOf(31)
        for (i in 25 downTo 0) {
            out[i] = CROCKFORD[value.and(mask).toInt()]
            value = value.shiftRight(5)
        }
        return String(out)
    }
}
