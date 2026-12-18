# mobile/ — Android capture app (M02)

Kotlin/Compose app `org.margatlas.capture` writing survey packages that satisfy the M01 contracts.
Full documentation, safety behaviour, timing limitations, test results and the **real-device test
procedure**: [docs/MOBILE.md](../docs/MOBILE.md).

```bash
cd mobile
./gradlew assembleDebug testDebugUnitTest          # build + JVM unit tests
../scripts/check_mobile.sh                          # + Python validation, + instrumented tests if a device is attached
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Requires the Android SDK (platform 37, build-tools 36) at `~/Android/Sdk` (`local.properties`, git-ignored).
