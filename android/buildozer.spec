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
# Receiver declarations live in src/android/manifest_application.xml and are
# injected inside <application> by the workflow's p4a template patch (buildozer
# only exposes root-level extra_manifest_xml, which would misplace <receiver>;
# extra_manifest_application_xml is not a supported buildozer spec key).
android.api = 36
android.minapi = 24
android.ndk = 28c
android.ndk_api = 24
android.sdk = 36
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
