# Greeni for Android

A small app that opens the Greeni site full screen. Greeni pages stay in the app; Maps, phone, UPI and other
links open in their own apps. Camera and gallery uploads, the live
freshness camera (from version 1.1), the share sheet, printing and the back button work.
Not included: push alerts (Android web views do not support Web Push).

Build (needs Android Studio, and `JAVA_HOME` set to its `jbr` folder):

    gradlew assembleRelease                                    # app/build/outputs/apk/release/app-release.apk
    gradlew assembleRelease -PgreeniUrl=https://your.domain    # open another address
    gradlew assembleDebug -PgreeniDebugUrl=http://10.0.2.2:5000    # emulator, against a local copy

Without a `keystore.properties` file the release build is signed with this computer's debug key: fine for sharing
the APK, not accepted by Google Play. For Play, make a release key, keep it backed up and out of git, and list it in
`keystore.properties` (storeFile, storePassword, keyAlias, keyPassword). Raise `versionCode` for every update.
