#!/usr/bin/env python3
"""Run once after `flutter create` (see README): adds what calls, the camera, voice input and push need —
including Android's notification channels, so pushes pop up on the screen (see CHANNELS below).

    cd mobile
    flutter create --org gm.easysolutions --project-name taptap_app --platforms android,ios .
    python3 tool/configure_platforms.py

Works with only one platform made too (GitHub's Android job makes only android/, the iPhone job only ios/):
a platform that is not there is skipped. It fails only when neither is there, or a change it must make
could not be made. Safe to run again: nothing is added twice.
"""
import json
import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ok = True
found = 0


def say(msg):
    print('  ' + msg)


# ── Android ──
man = ROOT / 'android/app/src/main/AndroidManifest.xml'
if man.exists():
    found += 1
    s = man.read_text()
    perms = ['INTERNET', 'RECORD_AUDIO', 'CAMERA', 'MODIFY_AUDIO_SETTINGS', 'BLUETOOTH_CONNECT', 'ACCESS_NETWORK_STATE',
             'CHANGE_NETWORK_STATE', 'POST_NOTIFICATIONS', 'USE_FULL_SCREEN_INTENT', 'FOREGROUND_SERVICE', 'WAKE_LOCK', 'VIBRATE',
             'FOREGROUND_SERVICE_PHONE_CALL', 'FOREGROUND_SERVICE_MICROPHONE', 'FOREGROUND_SERVICE_CAMERA',
             'REQUEST_IGNORE_BATTERY_OPTIMIZATIONS']
    add = ''.join(f'    <uses-permission android:name="android.permission.{p}"/>\n' for p in perms
                  if f'android.permission.{p}"' not in s)
    if add:
        s = re.sub(r'(<manifest[^>]*>\n)', lambda m: m.group(1) + add, s, count=1)
        say(f'Android: {add.count("uses-permission")} permissions added')
    queries = ('    <queries>\n'
               '        <intent><action android:name="android.speech.RecognitionService"/></intent>\n'
               '        <intent><action android:name="android.intent.action.DIAL"/><data android:scheme="tel"/></intent>\n'
               '        <intent><action android:name="android.intent.action.VIEW"/><data android:scheme="https"/></intent>\n'
               '    </queries>\n')
    if 'android.speech.RecognitionService' not in s:
        s = s.replace('</manifest>', queries + '</manifest>')
        say('Android: <queries> for voice input, phone calls and links added')
    if 'android:showWhenLocked' not in s:
        s = s.replace('android:name=".MainActivity"', 'android:name=".MainActivity"\n            android:showWhenLocked="true"\n            android:turnScreenOn="true"', 1)
        say('Android: incoming calls can show over the lock screen')
    # One app window for answered calls (flutter_callkit_incoming), WITHOUT singleInstance. singleInstance puts every
    # screen the app opens for an answer in another task, and Android cancels that answer at once: the
    # "Allow notifications?" prompt (Android 13+) could never be answered, so fresh installs stayed silent — no push
    # was ever shown — and the photo picker in chat came back empty. singleTask keeps one window and lets them work.
    for mode in ('singleTop', 'singleInstance'):
        if f'android:launchMode="{mode}"' in s:
            s = s.replace(f'android:launchMode="{mode}"', 'android:launchMode="singleTask"', 1)
            say(f'Android: one app window for answered calls (launchMode {mode} → singleTask)')
    # the app's name under the icon (flutter create calls it "taptap_app")
    s2 = re.sub(r'android:label="[^"]*"', 'android:label="TapTap"', s, count=1)
    if s2 != s:
        s = s2
        say('Android: app name "TapTap"')
    if 'android:roundIcon' not in s:
        s = s.replace('android:icon="@mipmap/ic_launcher"', 'android:icon="@mipmap/ic_launcher"\n        android:roundIcon="@mipmap/ic_launcher_round"', 1)
    if 'default_notification_icon' not in s:
        # the TapTap mark in the status bar (Android shows a grey square for a full-colour icon)
        s = s.replace('</application>', '    <meta-data android:name="com.google.firebase.messaging.default_notification_icon"\n'
                                        '            android:resource="@drawable/ic_stat_taptap"/>\n'
                                        '    <meta-data android:name="com.google.firebase.messaging.default_notification_color"\n'
                                        '            android:resource="@color/taptap_brand"/>\n    </application>', 1)
        say('Android: TapTap notification icon')
    if 'TapTapCallService' not in s:
        # The "call in progress" service (MainActivity.kt: TapTapCallService). Not exported; microphone (+ camera for
        # video); stops with the app's task — a call cannot outlive the app that runs it.
        s = s.replace('</application>', '    <service android:name=".TapTapCallService" android:exported="false"\n'
                                        '            android:foregroundServiceType="microphone|camera" android:stopWithTask="true"/>\n'
                                        '    </application>', 1)
        say('Android: TapTap call service (keeps a call and its microphone while TapTap is not on screen)')
    if 'default_notification_channel_id' not in s:
        # a push that names no channel (or one this phone does not have yet) still pops up
        s = s.replace('</application>', '    <meta-data android:name="com.google.firebase.messaging.default_notification_channel_id"\n'
                                        '            android:value="tt_alerts"/>\n    </application>', 1)
        say('Android: pushes without a channel use "Business alerts"')
    man.write_text(s)
else:
    say('Android: no android/ folder — skipped')

# ── App icon (tool/brand/: made from the TapTap Network logo) ──
BRAND = ROOT / 'tool/brand'
res = ROOT / 'android/app/src/main/res'
if man.exists() and (BRAND / 'android/res').exists():
    n = 0
    for f in (BRAND / 'android/res').glob('*/*.png'):
        dst = res / f.parent.name / f.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, dst)
        n += 1
    # adaptive icon (Android 8+): the mark on white, the phone picks the shape (circle, squircle…)
    (res / 'mipmap-anydpi-v26').mkdir(parents=True, exist_ok=True)
    adaptive = ('<?xml version="1.0" encoding="utf-8"?>\n<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
                '    <background android:drawable="@color/ic_launcher_background"/>\n'
                '    <foreground android:drawable="@mipmap/ic_launcher_foreground"/>\n'
                '    <monochrome android:drawable="@mipmap/ic_launcher_foreground"/>\n</adaptive-icon>\n')
    for name in ('ic_launcher.xml', 'ic_launcher_round.xml'):
        (res / 'mipmap-anydpi-v26' / name).write_text(adaptive)
    (res / 'values').mkdir(parents=True, exist_ok=True)
    (res / 'values/taptap_colors.xml').write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <color name="ic_launcher_background">#FFFFFF</color>\n'
        '    <color name="taptap_brand">#1366E4</color>\n</resources>\n')
    # the moment before Flutter starts (older Android): white with the mark in the middle
    launch = ('<?xml version="1.0" encoding="utf-8"?>\n<layer-list xmlns:android="http://schemas.android.com/apk/res/android">\n'
              '    <item android:drawable="@android:color/white"/>\n'
              '    <item><bitmap android:gravity="center" android:src="@mipmap/ic_launcher_foreground"/></item>\n</layer-list>\n')
    for d in ('drawable', 'drawable-v21'):
        if (res / d / 'launch_background.xml').exists():
            (res / d / 'launch_background.xml').write_text(launch)
    say(f'Android: TapTap app icon ({n} images, adaptive + round), launch screen')

# ── Android notification channels ──
# One channel per kind of push (core/mobile_push.py KINDS), all at HIGH importance: that is what makes Android
# show a notification as a pop-up (heads-up) instead of only an icon in the status bar. Made when the app starts,
# in MainActivity, which also lets the app open the phone's notification settings for TapTap.
CHANNELS = [
    ('tt_chat', 'Chat messages', 'New messages from your team and TapTap support'),
    ('tt_complaints', 'Customer complaints', 'A customer reported a voucher from your Wi-Fi page'),
    ('tt_calls_missed', 'Missed customer calls', 'Nobody answered a customer who called from the Wi-Fi page'),
    ('tt_alerts', 'Business alerts', 'Stock low, router offline, agents and the vouchers you track'),
    ('tt_vouchers', 'Vouchers made by the team', 'Someone else on the team generated vouchers'),
    ('tt_community', 'Community', 'Replies to you, mentions and TapTap news in the community'),
]
MARK = '// TapTap notification channels — written by tool/configure_platforms.py'
PLAIN = re.compile(r'^\s*package\s+([\w.]+)\s*import\s+io\.flutter\.embedding\.android\.FlutterActivity\s*'
                   r'class\s+MainActivity\s*:\s*FlutterActivity\(\)\s*(\{\s*\})?\s*$')
acts = sorted((ROOT / 'android/app/src/main').glob('**/MainActivity.kt')) if man.exists() else []
if man.exists() and not acts:
    ok = False
    say('Android: MainActivity.kt not found — notification channels not made')
for act in acts[:1]:
    src = act.read_text()
    pkg = re.search(r'^\s*package\s+([\w.]+)', src, re.M)
    if MARK not in src and not PLAIN.match(src):
        ok = False
        say(f'Android: {act.name} was changed by hand — add the notification channels yourself (see CHANNELS in this script)')
    elif pkg:
        rows = ',\n'.join(f'            Triple("{i}", "{n}", "{d}")' for i, n, d in CHANNELS)
        act.write_text(f'''package {pkg.group(1)}

{MARK} (safe to re-run).
// Every kind of TapTap push has its own channel at high importance, so Android pops it up on the screen;
// people can still change each one under Settings → Apps → TapTap → Notifications.
// Also: the app's health (lib/app/health.dart) — a Java/Kotlin crash's stack trace is kept for the next start, and
// Android's own record of why the app last stopped (native crash with its tombstone, freeze, killed) is read back;
// and calls (lib/calls/call_service.dart): the "call in progress" service, and the screen going dark at the ear.

import android.Manifest
import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.Ringtone
import android.media.RingtoneManager
import android.media.ToneGenerator
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.io.File

class MainActivity : FlutterActivity() {{
    // sounds while the app is open (lib/app/sounds.dart): ringtone for an incoming call, ringback while calling
    private var ringtone: Ringtone? = null
    private var note: Ringtone? = null
    private var tone: ToneGenerator? = null
    // lib/calls/call_service.dart: the answer to "may TapTap use Nearby devices (a Bluetooth headset)?"
    private var nearbyAsk: MethodChannel.Result? = null
    // lib/calls/call_engine.dart: the screen goes dark while the phone is at the ear (no cheek on "Hang up")
    private var ear: PowerManager.WakeLock? = null

    override fun onCreate(savedInstanceState: Bundle?) {{
        keepCrashes()
        super.onCreate(savedInstanceState)
        createChannels()
    }}

    override fun onDestroy() {{
        stopSounds()
        atEar(false)
        callEvents = null
        super.onDestroy()
    }}

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {{
        super.configureFlutterEngine(flutterEngine)
        // native → Dart: "Hang up" pressed on the call-in-progress notification (TapTapCallService)
        callEvents = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "taptap/call")
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "taptap/notifications").setMethodCallHandler {{ call, result ->
            when (call.method) {{
                "openSettings" -> {{
                    val intent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {{
                        Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
                    }} else {{
                        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
                    }}
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    try {{
                        startActivity(intent)
                        result.success(true)
                    }} catch (e: Exception) {{
                        result.success(false)
                    }}
                }}
                "createChannels" -> {{
                    createChannels()
                    result.success(true)
                }}
                // Check delivery: are notifications on for TapTap, and which kinds were switched off in the phone's settings
                "notificationState" -> {{
                    val manager = getSystemService(NotificationManager::class.java)
                    val off = ArrayList<String>()
                    if (manager != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {{
                        for (ch in manager.notificationChannels) {{
                            if (ch.importance == NotificationManager.IMPORTANCE_NONE) off.add(ch.name.toString())
                        }}
                    }}
                    result.success(mapOf("enabled" to (manager?.areNotificationsEnabled() ?: true), "off" to off))
                }}
                "sound" -> result.success(playSound(call.argument<String>("kind") ?: ""))
                "soundStop" -> {{
                    stopSounds()
                    result.success(true)
                }}
                // Battery saver: may Android stop TapTap in the background (then pushes and calls do not arrive)?
                "batteryOptimized" -> {{
                    val pm = getSystemService(PowerManager::class.java)
                    result.success(Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && pm != null && !pm.isIgnoringBatteryOptimizations(packageName))
                }}
                // Ask to let TapTap run in the background: the phone's own "Allow" dialog, else its battery page
                "allowBackground" -> {{
                    var opened = false
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {{
                        val intents = listOf(
                            Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + packageName)),
                            Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS),
                            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
                        )
                        for (intent in intents) {{
                            if (opened) break
                            try {{
                                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                startActivity(intent)
                                opened = true
                            }} catch (e: Exception) {{
                            }}
                        }}
                    }}
                    result.success(opened)
                }}
                // lib/app/health.dart: which phone this is, the crash kept from last time, Android's exit records
                "deviceInfo" -> result.success(mapOf(
                    "maker" to Build.MANUFACTURER, "model" to Build.MODEL,
                    "release" to Build.VERSION.RELEASE, "sdk" to Build.VERSION.SDK_INT
                ))
                "lastCrash" -> result.success(takeCrash())
                "exitReasons" -> result.success(exitReasons(call.argument<Number>("since")?.toLong() ?: 0L))
                // lib/calls/call_service.dart: Android 12+ needs "Nearby devices" for a Bluetooth headset in calls
                "nearbyForCalls" -> askNearby(result)
                // lib/calls/call_service.dart: the call-in-progress notification on / off
                "callKeep" -> result.success(callKeep(call.argument<Boolean>("on") ?: false,
                    call.argument<String>("name") ?: "TapTap call", call.argument<Boolean>("video") ?: false))
                // lib/calls/call_engine.dart: dark screen at the ear during a voice call
                "atEar" -> result.success(atEar(call.argument<Boolean>("on") ?: false))
                else -> result.notImplemented()
            }}
        }}
    }}

    private fun playSound(kind: String): Boolean {{
        try {{
            when (kind) {{
                "ring" -> {{
                    stopSounds()
                    val uri = RingtoneManager.getActualDefaultRingtoneUri(this, RingtoneManager.TYPE_RINGTONE)
                        ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE) ?: return false
                    val r = RingtoneManager.getRingtone(this, uri) ?: return false
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) r.isLooping = true
                    r.play()
                    ringtone = r
                }}
                "ringback" -> {{
                    stopSounds()
                    val t = ToneGenerator(AudioManager.STREAM_VOICE_CALL, 70)
                    t.startTone(ToneGenerator.TONE_SUP_RINGTONE)
                    tone = t
                }}
                "notify" -> {{
                    val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION) ?: return false
                    val r = RingtoneManager.getRingtone(this, uri) ?: return false
                    note = r
                    r.play()
                }}
                else -> return false
            }}
            return true
        }} catch (e: Exception) {{
            return false
        }}
    }}

    private fun stopSounds() {{
        try {{
            ringtone?.stop()
        }} catch (e: Exception) {{
        }}
        ringtone = null
        try {{
            tone?.stopTone()
            tone?.release()
        }} catch (e: Exception) {{
        }}
        tone = null
    }}

    // ── the app's health (lib/app/health.dart) ──
    private fun keepCrashes() {{
        val previous = Thread.getDefaultUncaughtExceptionHandler()
        if (previous is CrashKeeper) return
        Thread.setDefaultUncaughtExceptionHandler(CrashKeeper(applicationContext, previous))
    }}

    private fun takeCrash(): Map<String, Any>? {{
        val f = File(filesDir, CrashKeeper.FILE)
        if (!f.exists()) return null
        return try {{
            val parts = f.readText().split("\\n", limit = 3)
            f.delete()
            if (parts.size < 3) null
            else mapOf("time" to (parts[0].toLongOrNull() ?: 0L), "thread" to parts[1], "trace" to parts[2])
        }} catch (e: Exception) {{
            f.delete()
            null
        }}
    }}

    private fun exitReasons(since: Long): List<Map<String, Any?>> {{
        val out = ArrayList<Map<String, Any?>>()
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return out
        try {{
            val am = getSystemService(ActivityManager::class.java) ?: return out
            for (info in am.getHistoricalProcessExitReasons(packageName, 0, 8)) {{
                if (info.timestamp <= since) continue
                var trace = ""
                val isNative = info.reason == ApplicationExitInfo.REASON_CRASH_NATIVE
                if (info.reason == ApplicationExitInfo.REASON_ANR || isNative) {{
                    try {{
                        info.traceInputStream?.use {{ s ->
                            // a native crash: the whole tombstone (usually under 1 MB) — the app's log it keeps is at the end
                            val buf = ByteArray(if (isNative) 3000000 else 16000)
                            var n = 0
                            while (n < buf.size) {{
                                val r = s.read(buf, n, buf.size - n)
                                if (r <= 0) break
                                n += r
                            }}
                            // ANR: a text dump. Native crash (Android 12+): the tombstone, a protobuf — its readable
                            // strings (abort message, the libraries and functions on the crashing thread) are kept.
                            trace = if (isNative) readable(buf, n) else String(buf, 0, n, Charsets.UTF_8)
                        }}
                    }} catch (e: Exception) {{
                    }}
                }}
                out.add(mapOf(
                    "reason" to info.reason, "time" to info.timestamp, "description" to (info.description ?: ""),
                    "status" to info.status, "importance" to info.importance, "pss" to info.pss, "rss" to info.rss,
                    "trace" to trace
                ))
            }}
        }} catch (e: Exception) {{
        }}
        return out
    }}

    // The tombstone's readable strings: the crashing thread first (abort message, libraries, functions), then — found
    // anywhere in it — the lines of the app's own log that name the error behind it. A native abort is often only the
    // messenger: WebRTC's "jvm.cc line 81" means a Java exception was thrown on one of its threads, and that exception
    // is written to the log just before; it is put first, so the report says what actually went wrong.
    private fun readable(bytes: ByteArray, n: Int): String {{
        val out = LinkedHashSet<String>()
        val why = LinkedHashSet<String>()
        val run = StringBuilder()
        for (i in 0..n) {{
            val c = if (i < n) bytes[i].toInt() and 0xff else 0
            if (c in 32..126) {{
                run.append(c.toChar())
                continue
            }}
            if (run.length >= 6) {{
                val text = run.toString()
                if (out.size < 240) out.add(text)
                if (why.size < 120 && CRASH_WORDS.any {{ text.contains(it) }}) why.add(text.trim())
            }}
            run.setLength(0)
        }}
        val head = out.joinToString("\\n")
        if (why.isEmpty()) return head.take(12000)
        return "-- the error behind it (app log) --\\n" + why.joinToString("\\n").take(6000) +
            "\\n-- the crash --\\n" + head.take(9000)
    }}

    private val CRASH_WORDS = listOf("Exception", "Error:", "Caused by", "at org.webrtc.", "at com.cloudwebrtc.",
        "at io.flutter.", "at gm.easysolutions.", "Fatal error", "Check failed", "FATAL")

    // ── calls ──
    // Never startForegroundService(): the app is on screen when a call starts, so a plain start is allowed, and the
    // service makes itself a foreground service at once. Start and stop both reach it through onStartCommand, in
    // order — a call that ends at once can never stop it before that (which closes the app on Android 8–14).
    private fun callKeep(on: Boolean, name: String, video: Boolean): Boolean {{
        val intent = Intent(this, TapTapCallService::class.java)
        if (on) {{
            intent.putExtra("name", name).putExtra("video", video)
        }} else {{
            intent.action = TapTapCallService.ACTION_STOP
        }}
        return try {{
            startService(intent)
            true
        }} catch (e: Exception) {{
            // not allowed to start from the background: when stopping, it was not running as a foreground service
            if (!on) {{
                try {{
                    stopService(Intent(this, TapTapCallService::class.java))
                }} catch (ignored: Exception) {{
                }}
            }}
            false
        }}
    }}

    private fun atEar(on: Boolean): Boolean {{
        return try {{
            if (on) {{
                if (ear?.isHeld == true) return true
                val pm = getSystemService(PowerManager::class.java) ?: return false
                if (!pm.isWakeLockLevelSupported(PowerManager.PROXIMITY_SCREEN_OFF_WAKE_LOCK)) return false
                val lock = pm.newWakeLock(PowerManager.PROXIMITY_SCREEN_OFF_WAKE_LOCK, "taptap:call-at-ear")
                lock.setReferenceCounted(false)
                lock.acquire(4 * 60 * 60 * 1000L)
                ear = lock
            }} else {{
                val lock = ear
                ear = null
                if (lock?.isHeld == true) lock.release(PowerManager.RELEASE_FLAG_WAIT_FOR_NO_PROXIMITY)
            }}
            true
        }} catch (e: Exception) {{
            false
        }}
    }}

    private fun askNearby(result: MethodChannel.Result) {{
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S ||
            checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED) {{
            result.success(true)
            return
        }}
        // only when a Bluetooth headset is connected right now (no permission is needed to see that)
        val audio = getSystemService(AudioManager::class.java)
        val headset = audio?.getDevices(AudioManager.GET_DEVICES_OUTPUTS)?.any {{
            it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO || it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP ||
                it.type == AudioDeviceInfo.TYPE_BLE_HEADSET
        }} ?: false
        if (!headset || nearbyAsk != null) {{
            result.success(false)
            return
        }}
        nearbyAsk = result
        requestPermissions(arrayOf(Manifest.permission.BLUETOOTH_CONNECT), NEARBY_REQUEST)
    }}

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {{
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == NEARBY_REQUEST) {{
            val r = nearbyAsk
            nearbyAsk = null
            r?.success(grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED)
        }}
    }}

    private fun createChannels() {{
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(NotificationManager::class.java) ?: return
        val channels = listOf(
{rows}
        )
        // the phone's notification sound, set explicitly (some phones make a silent channel without it)
        val sound = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
        val audio = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_NOTIFICATION)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()
        for ((id, name, text) in channels) {{
            val channel = NotificationChannel(id, name, NotificationManager.IMPORTANCE_HIGH)
            channel.description = text
            channel.enableVibration(true)
            channel.enableLights(true)
            channel.lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            if (sound != null) channel.setSound(sound, audio)
            manager.createNotificationChannel(channel)
        }}
    }}

    companion object {{
        private const val NEARBY_REQUEST = 4711
        // the Flutter side of "taptap/call" while the app runs (TapTapCallService reports "Hang up" on it)
        var callEvents: MethodChannel? = null
    }}
}}

// The "call in progress" notification while a TapTap call is on (lib/calls/call_service.dart): a foreground service
// of type microphone (+ camera on video), so Android keeps the call — and its microphone — while TapTap is not on
// the screen. Started with startService and made a foreground service at once, in onStartCommand; stopped the same
// way (ACTION_STOP), so start and stop can never cross. If Android refuses the foreground part, it just stops.
class TapTapCallService : Service() {{
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {{
        when (intent?.action) {{
            ACTION_HANGUP -> {{
                try {{
                    MainActivity.callEvents?.invokeMethod("hangup", null)
                }} catch (e: Exception) {{
                }}
                stop(startId)
            }}
            ACTION_STOP -> stop(startId)
            else -> {{
                if (intent == null || !promote(intent.getStringExtra("name") ?: "TapTap call", intent.getBooleanExtra("video", false))) {{
                    stop(startId)
                }}
            }}
        }}
        return START_NOT_STICKY
    }}

    private fun stop(startId: Int) {{
        try {{
            stopForeground(Service.STOP_FOREGROUND_REMOVE)
        }} catch (e: Exception) {{
        }}
        stopSelfResult(startId)          // a newer start (the next call) keeps it running
    }}

    private fun granted(p: String) = checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    private fun promote(name: String, video: Boolean): Boolean {{
        return try {{
            val note = notification(name, video)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {{
                var type = 0
                if (granted(Manifest.permission.RECORD_AUDIO)) type = type or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                if (video && granted(Manifest.permission.CAMERA)) type = type or ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
                if (type == 0) return false
                startForeground(NOTE_ID, note, type)
            }} else {{
                startForeground(NOTE_ID, note)
            }}
            true
        }} catch (e: Throwable) {{
            Log.w("TapTapCall", "call notification refused", e)
            false
        }}
    }}

    private fun notification(name: String, video: Boolean): Notification {{
        val manager = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && manager != null && manager.getNotificationChannel(CHANNEL) == null) {{
            val ch = NotificationChannel(CHANNEL, "Call in progress", NotificationManager.IMPORTANCE_LOW)
            ch.description = "Shown while a TapTap call is on"
            ch.setSound(null, null)
            manager.createNotificationChannel(ch)
        }}
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        val open = packageManager.getLaunchIntentForPackage(packageName)
        open?.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT)
        val hangup = PendingIntent.getService(this, 2, Intent(this, TapTapCallService::class.java).setAction(ACTION_HANGUP), flags)
        val b = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) Notification.Builder(this, CHANNEL) else Notification.Builder(this)
        var icon = resources.getIdentifier("ic_stat_taptap", "drawable", packageName)
        if (icon == 0) icon = android.R.drawable.sym_call_outgoing
        b.setContentTitle(name)
            .setContentText(if (video) "TapTap video call · tap to return" else "TapTap call · tap to return")
            .setSmallIcon(icon)
            .setOngoing(true)
            .setShowWhen(true)
            .setUsesChronometer(true)
            .setCategory(Notification.CATEGORY_CALL)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Hang up", hangup)
        if (open != null) b.setContentIntent(PendingIntent.getActivity(this, 1, open, flags))
        return b.build()
    }}

    companion object {{
        const val ACTION_STOP = "taptap.call.STOP"
        const val ACTION_HANGUP = "taptap.call.HANGUP"
        private const val CHANNEL = "tt_call_ongoing"
        private const val NOTE_ID = 7311
    }}
}}

// A crash in Java/Kotlin code (a plugin's) closes the app; its stack trace is kept here for lib/app/health.dart,
// which sends it to TapTap after the next start. Then Android's own handler runs as before.
class CrashKeeper(private val context: Context, private val next: Thread.UncaughtExceptionHandler?) : Thread.UncaughtExceptionHandler {{
    override fun uncaughtException(t: Thread, e: Throwable) {{
        try {{
            val trace = Log.getStackTraceString(e)
            File(context.filesDir, FILE).writeText(System.currentTimeMillis().toString() + "\\n" + t.name + "\\n" + trace.take(20000))
        }} catch (ignored: Throwable) {{
        }}
        next?.uncaughtException(t, e)
    }}

    companion object {{
        const val FILE = "taptap-crash.txt"
    }}
}}
''')
        say(f'Android: {len(CHANNELS)} notification channels (pop up on screen) in {act.name}')

# ── Release builds shrink the code (R8). Without these rules the incoming-call screen's own classes are renamed and
# ringing a closed phone breaks in the APK only (flutter_callkit_incoming's README asks for the first rule).
# Flutter's Gradle plugin reads android/app/proguard-rules.pro by itself.
KEEP = ['-keep class com.hiennv.flutter_callkit_incoming.** { *; }',
        '-keep class io.flutter.plugins.firebase.messaging.** { *; }',
        '-dontwarn com.hiennv.flutter_callkit_incoming.**']
if man.exists():
    pro = ROOT / 'android/app/proguard-rules.pro'
    have = pro.read_text() if pro.exists() else ''
    missing = [k for k in KEEP if k not in have]
    if missing:
        pro.write_text(have + ('' if not have or have.endswith('\n') else '\n')
                       + '# TapTap — tool/configure_platforms.py\n' + '\n'.join(missing) + '\n')
        say(f'Android: {len(missing)} keep rules for release builds (incoming calls, push) in proguard-rules.pro')

for g in (ROOT / 'android/app/build.gradle.kts', ROOT / 'android/app/build.gradle'):
    if g.exists():
        s = g.read_text()
        s2 = re.sub(r'minSdk(Version)?\s*=?\s*flutter\.minSdkVersion', lambda m: 'minSdk = 24' if g.suffix == '.kts' else 'minSdkVersion 24', s)
        if s2 != s:
            g.write_text(s2)
            say(f'Android: minSdk 24 in {g.name}')
        break

# Release builds skip "lint vital": it analyses every plugin's own Android code (firebase_core, callkit, webrtc…),
# finds nothing in this app to stop a release for, and a bug in the lint tool itself — like its Java 21 call on a
# Java 17 build — failed the whole APK build. `flutter analyze` and the tests still check the app's own code.
for g in (ROOT / 'android/app/build.gradle.kts', ROOT / 'android/app/build.gradle'):
    if g.exists():
        s = g.read_text()
        if 'checkReleaseBuilds' not in s:
            block = ('    lint {\n        checkReleaseBuilds = false\n    }\n' if g.suffix == '.kts'
                     else '    lint {\n        checkReleaseBuilds false\n    }\n')
            s2 = re.sub(r'(^android\s*\{[^\n]*\n)', lambda m: m.group(1) + block, s, count=1, flags=re.M)
            if s2 != s:
                g.write_text(s2)
                say(f'Android: release builds skip lint vital (plugins\' lint) in {g.name}')
            else:
                ok = False
                say(f'Android: could not find the android {{ }} block in {g.name} — add lint {{ checkReleaseBuilds = false }} by hand')
        break

# ── Firebase (Android): only when android/app/google-services.json is there (CI writes it from a secret) ──
gs = ROOT / 'android/app/google-services.json'
if not man.exists():
    pass
elif gs.exists():
    for settings in (ROOT / 'android/settings.gradle.kts', ROOT / 'android/settings.gradle'):
        if settings.exists():
            s = settings.read_text()
            if 'com.google.gms.google-services' not in s:
                kts = settings.suffix == '.kts'
                line = ('    id("com.google.gms.google-services") version "4.4.2" apply false\n' if kts
                        else "    id 'com.google.gms.google-services' version '4.4.2' apply false\n")
                s2 = re.sub(r'(\n\s*id[ (]["\']dev\.flutter\.flutter-plugin-loader["\'][^\n]*\n)', lambda m: m.group(1) + line, s, count=1)
                if s2 != s:
                    settings.write_text(s2)
                    say(f'Firebase: Google services plugin declared in {settings.name}')
                else:
                    ok = False
                    say(f'Firebase: could not find the plugins block in {settings.name} — add the Google services plugin by hand')
            break
    for g in (ROOT / 'android/app/build.gradle.kts', ROOT / 'android/app/build.gradle'):
        if g.exists():
            s = g.read_text()
            if 'com.google.gms.google-services' not in s:
                line = '    id("com.google.gms.google-services")\n' if g.suffix == '.kts' else "    id 'com.google.gms.google-services'\n"
                s2 = re.sub(r'(\n\s*id[ (]["\']dev\.flutter\.flutter-gradle-plugin["\'][^\n]*\n)', lambda m: m.group(1) + line, s, count=1)
                if s2 != s:
                    g.write_text(s2)
                    say(f'Firebase: Google services plugin applied in app/{g.name}')
                else:
                    ok = False
                    say(f'Firebase: could not find the plugins block in app/{g.name} — add the Google services plugin by hand')
            break
else:
    say('Firebase: no google-services.json — push stays off (the app still works while open)')

# ── iPhone ──
plist = ROOT / 'ios/Runner/Info.plist'
if plist.exists():
    found += 1
    s = plist.read_text()
    keys = {
        'NSMicrophoneUsageDescription': 'TapTap uses the microphone for calls and voice messages with your team and customers.',
        'NSCameraUsageDescription': 'TapTap uses the camera to show something during a call and to send photos in chat.',
        'NSPhotoLibraryUsageDescription': 'TapTap lets you send photos from your library in chat.',
        'NSSpeechRecognitionUsageDescription': 'TapTap turns what you say into a question for Fit.',
    }
    add = ''.join(f'\t<key>{k}</key>\n\t<string>{v}</string>\n' for k, v in keys.items() if f'<key>{k}</key>' not in s)
    if '<key>UIBackgroundModes</key>' not in s:
        add += ('\t<key>UIBackgroundModes</key>\n\t<array>\n\t\t<string>audio</string>\n\t\t<string>voip</string>\n'
                '\t\t<string>remote-notification</string>\n\t\t<string>fetch</string>\n\t</array>\n')
    if add:
        i = s.rindex('</dict>')
        s = s[:i] + add + s[i:]
        plist.write_text(s)
        say('iPhone: microphone, camera, photos, speech and background-call settings added')
else:
    say('iPhone: no ios/ folder — skipped')

# iPhone app icon: one 1024 image (Xcode makes the other sizes)
icon_set = ROOT / 'ios/Runner/Assets.xcassets/AppIcon.appiconset'
if icon_set.exists() and (BRAND / 'ios/AppIcon-1024.png').exists():
    for old in icon_set.glob('*.png'):
        old.unlink()
    shutil.copyfile(BRAND / 'ios/AppIcon-1024.png', icon_set / 'AppIcon-1024.png')
    (icon_set / 'Contents.json').write_text(json.dumps({
        'images': [{'filename': 'AppIcon-1024.png', 'idiom': 'universal', 'platform': 'ios', 'size': '1024x1024'}],
        'info': {'author': 'xcode', 'version': 1}}, indent=2))
    say('iPhone: TapTap app icon')
if plist.exists():
    s = plist.read_text()
    s2 = re.sub(r'(<key>CFBundleDisplayName</key>\s*<string>)[^<]*(</string>)', r'\1TapTap\2', s, count=1)
    if s2 != s:
        plist.write_text(s2)
        say('iPhone: app name "TapTap"')

# iOS 15 minimum: flutter_callkit_incoming 3.1.6 (the call screen) needs it, and current Xcode refuses anything older.
IOS_MIN = '15.0'
pod = ROOT / 'ios/Podfile'
if pod.exists():
    s = pod.read_text()
    s2 = re.sub(r"#?\s*platform :ios, '[\d.]+'", f"platform :ios, '{IOS_MIN}'", s, count=1)
    if 'IPHONEOS_DEPLOYMENT_TARGET' not in s2:
        # pods that declare a very old minimum are built for ours too (else Xcode warns or refuses)
        s2 = s2.replace('    flutter_additional_ios_build_settings(target)\n',
                        '    flutter_additional_ios_build_settings(target)\n'
                        '    target.build_configurations.each do |config|\n'
                        f"      config.build_settings['IPHONEOS_DEPLOYMENT_TARGET'] = '{IOS_MIN}'\n"
                        '    end\n', 1)
    if s2 != s:
        pod.write_text(s2)
        say(f'iPhone: iOS {IOS_MIN} minimum in Podfile')
for f, rx, rep_ in ((ROOT / 'ios/Runner.xcodeproj/project.pbxproj', r'IPHONEOS_DEPLOYMENT_TARGET = [\d.]+;', f'IPHONEOS_DEPLOYMENT_TARGET = {IOS_MIN};'),
                    (ROOT / 'ios/Flutter/AppFrameworkInfo.plist', r'(<key>MinimumOSVersion</key>\s*<string>)[\d.]+(</string>)', rf'\g<1>{IOS_MIN}\g<2>')):
    if f.exists():
        t = f.read_text()
        t2 = re.sub(rx, rep_, t)
        if t2 != t:
            f.write_text(t2)
            say(f'iPhone: iOS {IOS_MIN} minimum in {f.name}')

if not found:
    ok = False
    say('No android/ or ios/ folder — run flutter create first (see README)')
print('Done.' if ok else 'Not finished — see above.')
sys.exit(0 if ok else 1)
