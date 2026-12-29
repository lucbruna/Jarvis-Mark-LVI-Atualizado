[app]
title = JARVIS Mobile
package.name = jarvismobile
package.domain = com.lucbruna
source.dir = .
source.include_exts = py,kv,png,jpg,json
version = 0.1.0
requirements = python3,kivy,pyjnius,certifi
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,RECORD_AUDIO,VIBRATE,POST_NOTIFICATIONS,RECEIVE_BOOT_COMPLETED,FOREGROUND_SERVICE,FOREGROUND_SERVICE_DATA_SYNC
android.add_src = src
# The Android workflow injects this fragment inside <application> in the pinned
# python-for-android SDL2 manifest template before packaging.
android.api = 36
android.extra_manifest_application_xml = src/android/manifest_application.xml
# Required on targetSdk >= 30 (Android 11+) so SpeechRecognizer can discover
# the device's RecognitionService; injected at <manifest> root by Buildozer.
android.extra_manifest_xml = src/android/manifest_queries.xml
android.minapi = 24
android.ndk = 28c
android.ndk_api = 24
android.sdk_path = /usr/local/lib/android/sdk
android.skip_update = True
android.accept_sdk_license = True
android.archs = arm64-v8a
p4a.bootstrap = sdl2
p4a.branch = develop
p4a.commit = bb42398b3eb7cf4d8c156b0612d98dd46e76e43b

[buildozer]
log_level = 2
warn_on_root = 1
