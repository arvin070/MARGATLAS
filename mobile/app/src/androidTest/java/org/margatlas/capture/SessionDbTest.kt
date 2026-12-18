package org.margatlas.capture

import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.test.runTest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.margatlas.capture.data.SessionDb
import org.margatlas.capture.data.SessionEntity
import org.margatlas.capture.data.SessionStatus

@RunWith(AndroidJUnit4::class)
class SessionDbTest {
    private lateinit var db: SessionDb

    @Before fun open() {
        db = Room.inMemoryDatabaseBuilder(ApplicationProvider.getApplicationContext(), SessionDb::class.java).build()
    }

    @After fun close() = db.close()

    @Test fun insertUpdateAndFindUnfinished() = runTest {
        val dao = db.sessions()
        dao.insert(SessionEntity("svy_A", "/x", SessionStatus.RECORDING, null, "2026-01-01T00:00:00Z", draftJson = "{}"))
        dao.insert(SessionEntity("svy_B", "/y", SessionStatus.FINALIZED, "complete", "2026-01-02T00:00:00Z", draftJson = "{}"))
        assertEquals(listOf("svy_A"), dao.unfinished().map { it.surveyId })
        dao.update(dao.get("svy_A")!!.copy(status = SessionStatus.FINALIZED, sessionState = "partial_error"))
        assertEquals(0, dao.unfinished().size)
        assertEquals(listOf("svy_B", "svy_A"), dao.observeAll().first().map { it.surveyId })
    }
}
