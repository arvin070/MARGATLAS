package org.margatlas.capture

import android.app.Application
import org.margatlas.capture.data.SessionDb
import org.margatlas.capture.session.SessionController
import java.io.File

/** Manual DI container. Survey packages live in app-specific external storage (no network, no sharing). */
class App : Application() {
    lateinit var db: SessionDb
        private set
    lateinit var controller: SessionController
        private set

    override fun onCreate() {
        super.onCreate()
        db = SessionDb.create(this)
        val root = File(getExternalFilesDir(null) ?: filesDir, "surveys").apply { mkdirs() }
        controller = SessionController(this, db.sessions(), root)
    }
}
