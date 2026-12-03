"""mobile/tool/configure_platforms.py writes Kotlin and XML into a fresh `flutter create` project on every app build.
Nothing compiles that Kotlin before the APK build on GitHub, so its basic shape is checked here: a string literal
broken over two lines (a "\\n" in the template that became a real line break) failed the 1.10 build.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

TOOL = Path(settings.BASE_DIR) / 'mobile' / 'tool' / 'configure_platforms.py'
MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <application android:label="taptap_app" android:name="${applicationName}" android:icon="@mipmap/ic_launcher">
        <activity android:name=".MainActivity" android:exported="true" android:launchMode="singleTop">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity>
        <meta-data android:name="flutterEmbedding" android:value="2" />
    </application>
</manifest>
"""
ACTIVITY = 'package gm.easysolutions.taptap_app\n\nimport io.flutter.embedding.android.FlutterActivity\n\nclass MainActivity : FlutterActivity()\n'


class ConfigurePlatforms(SimpleTestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / 'tool').mkdir()
        shutil.copy(TOOL, self.root / 'tool' / 'configure_platforms.py')
        main = self.root / 'android/app/src/main'
        (main / 'kotlin/gm/easysolutions/taptap_app').mkdir(parents=True)
        (main / 'AndroidManifest.xml').write_text(MANIFEST)
        self.kt = main / 'kotlin/gm/easysolutions/taptap_app/MainActivity.kt'
        self.kt.write_text(ACTIVITY)
        self.manifest = main / 'AndroidManifest.xml'

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_tool(self):
        r = subprocess.run([sys.executable, str(self.root / 'tool' / 'configure_platforms.py')], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_kotlin_it_writes_is_well_formed(self):
        self.run_tool()
        src = self.kt.read_text()
        for n, line in enumerate(src.split('\n'), 1):
            bare = re.sub(r"'.'", '', re.sub(r'\\.', '', line))        # escapes and char literals out of the way
            self.assertEqual(bare.count('"') % 2, 0, f'MainActivity.kt line {n}: a string is not closed on its line: {line!r}')
        code = re.sub(r'"(\\.|[^"\\])*"', '""', src)                   # braces inside strings do not count
        code = re.sub(r'//[^\n]*', '', code)
        self.assertEqual(code.count('{'), code.count('}'), 'MainActivity.kt: unbalanced { }')
        self.assertEqual(code.count('('), code.count(')'), 'MainActivity.kt: unbalanced ( )')
        for part in ('class MainActivity : FlutterActivity()', 'class TapTapCallService : Service()', 'class CrashKeeper',
                     '"callKeep" ->', '"atEar" ->', 'var callEvents: MethodChannel?'):
            self.assertIn(part, src)

    def test_the_call_service_is_declared_once_and_safe_to_run_again(self):
        self.run_tool()
        first_kt, first_manifest = self.kt.read_text(), self.manifest.read_text()
        self.run_tool()
        self.assertEqual(self.kt.read_text(), first_kt)
        self.assertEqual(self.manifest.read_text(), first_manifest)
        m = first_manifest
        self.assertEqual(m.count('android:name=".TapTapCallService"'), 1)
        self.assertIn('android:foregroundServiceType="microphone|camera"', m)
        self.assertIn('android:exported="false"', m)
        for p in ('FOREGROUND_SERVICE_MICROPHONE', 'FOREGROUND_SERVICE_CAMERA', 'WAKE_LOCK', 'RECORD_AUDIO'):
            self.assertEqual(m.count(f'android.permission.{p}"'), 1, p)
