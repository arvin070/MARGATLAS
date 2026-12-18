package org.margatlas.capture

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeFalse
import org.junit.Test
import org.junit.runner.RunWith
import org.margatlas.capture.session.Check
import org.margatlas.capture.session.MountInput

/**
 * Run with permissions revoked FROM THE HOST beforehand (revoking in-process kills the app):
 *   adb shell pm revoke org.margatlas.capture android.permission.CAMERA   (see scripts/check_mobile.sh)
 * If permissions are granted the test is skipped (reported as skipped, never as passed).
 */
@RunWith(AndroidJUnit4::class)
class PermissionDeniedTest {
    @Test fun deniedPermissionsBlockPreflight() {
        val app = ApplicationProvider.getApplicationContext<App>()
        assumeFalse("permissions are granted; revoke from host first", app.controller.hasPermissions())
        app.controller.startSensors() // must be a no-op without permissions (no SecurityException)
        val pf = app.controller.preflight(MountInput(securedHandsFreeConfirmed = true, heightM = 1.0), 90)
        assertEquals(Check.FAIL, pf.items.first { it.key == "perm" }.check)
        assertFalse(pf.canStart)
    }
}
