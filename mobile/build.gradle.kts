plugins {
    alias(libs.plugins.android.application) apply false
    // Declared (not applied) so AGP's built-in Kotlin uses this KGP version, matching the compose/serialization plugins.
    alias(libs.plugins.kotlin.android) apply false
    alias(libs.plugins.kotlin.compose) apply false
    alias(libs.plugins.kotlin.serialization) apply false
    alias(libs.plugins.ksp) apply false
    alias(libs.plugins.room) apply false
}
