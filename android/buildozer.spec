[app]
title = JARVIS Mobile
package.name = jarvismobile
package.domain = com.lucbruna
source.dir = .
source.include_exts = py,kv,png,jpg,json
version = 0.1.0
requirements = python3,kivy,pyjnius
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,RECORD_AUDIO,VIBRATE,POST_NOTIFICATIONS,RECEIVE_BOOT_COMPLETED
android.add_src = src
android.extra_manifest_application_arguments = src/android/manifest_application.xml
android.api = 35
android.minapi = 24
android.ndk = 25b
android.sdk = 35
android.accept_sdk_license = True
android.archs = arm64-v8a
p4a.bootstrap = sdl2

[buildozer]
log_level = 2
warn_on_root = 1
