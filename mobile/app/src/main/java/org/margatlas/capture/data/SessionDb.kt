package org.margatlas.capture.data

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.Update
import kotlinx.coroutines.flow.Flow

/** Local index of survey sessions. The package files on disk are the record of truth; this table is a cache. */
enum class SessionStatus { RECORDING, FINALIZING, FINALIZED, FAILED }

@Entity(tableName = "sessions")
data class SessionEntity(
    @PrimaryKey val surveyId: String,
    val dirPath: String,
    val status: SessionStatus,
    /** Contract session_state: complete | partial_interrupted | partial_low_storage | partial_error */
    val sessionState: String?,
    val startedUtc: String,
    val endedUtc: String? = null,
    val durationS: Double? = null,
    val sizeBytes: Long? = null,
    val manifestSha256: String? = null,
    val note: String? = null,
    val lastExportUri: String? = null,
    /** SessionDraft JSON, used for crash recovery. */
    val draftJson: String,
)

@Dao
interface SessionDao {
    @Query("SELECT * FROM sessions ORDER BY startedUtc DESC")
    fun observeAll(): Flow<List<SessionEntity>>

    @Query("SELECT * FROM sessions WHERE surveyId = :id")
    suspend fun get(id: String): SessionEntity?

    @Query("SELECT * FROM sessions WHERE status IN ('RECORDING','FINALIZING')")
    suspend fun unfinished(): List<SessionEntity>

    @Insert
    suspend fun insert(s: SessionEntity)

    @Update
    suspend fun update(s: SessionEntity)
}

@Database(entities = [SessionEntity::class], version = 1, exportSchema = true)
abstract class SessionDb : RoomDatabase() {
    abstract fun sessions(): SessionDao

    companion object {
        fun create(context: Context) = Room.databaseBuilder(context, SessionDb::class.java, "sessions.db").build()
    }
}
