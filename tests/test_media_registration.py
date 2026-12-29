"""Execute verbatim Java registration predicates on a host JVM with controlled inputs.

These policy checks cover overlapping playback backends, video/PiP permissions,
and PiP ownership transitions. They do not emulate Android media routing,
Bluetooth, playback callbacks, or prove HyperOS device behavior.
"""
import os
import pathlib
import re
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE_ROOT = pathlib.Path(os.environ.get('TG_SOURCE_DIR', str(ROOT / 'Telegram')))
JAVA = pathlib.Path(os.environ['JAVA_HOME']) / 'bin'
SERVICE = pathlib.Path(os.environ.get('MUSIC_PLAYER_SERVICE_SOURCE', str(SOURCE_ROOT / 'TMessagesProj/src/main/java/org/telegram/messenger/MusicPlayerService.java')))
VIEWER = pathlib.Path(os.environ.get('PHOTO_VIEWER_SOURCE', str(SOURCE_ROOT / 'TMessagesProj/src/main/java/org/telegram/ui/PhotoViewer.java')))


class MediaRegistrationTest(unittest.TestCase):
    def test_pip_does_not_create_a_competing_session_for_a_player_that_already_has_one(self):
        viewer = VIEWER.read_text(encoding='utf-8')
        method = re.search(r'public androidx\.media3\.common\.Player getMediaSessionPlayer\(\) \{.*?\n        \}', viewer, re.S)
        self.assertIsNotNone(method, 'PhotoViewer no longer exposes its PiP media-session player.')
        host = (SOURCE_ROOT / 'TMessagesProj/src/main/java/org/telegram/utils/pip/SystemHost.java').read_text(encoding='utf-8')
        self.assertEqual(len(re.findall(r'new MediaSession\.Builder\(', host)), 1)
        self.assertRegex(host, r'player = session != null \? session\.content\.getMediaSessionPlayer\(\) : null;\s*'
                               r'if \(player == null\) \{\s*releaseMediaSession\(\);\s*return;')
        program = '''
class PipRegistrationProbe {
    static class VideoPlayer { Object player = new Object(); }
    static VideoPlayer videoPlayer;
    static Object videoMediaSession;
    static boolean embed;
    boolean isEmbed() { return embed; }
    METHOD
    public static void main(String[] args) {
        PipRegistrationProbe content = new PipRegistrationProbe();
        if (content.getMediaSessionPlayer() != null) throw new AssertionError("no player, no session");
        videoPlayer = new VideoPlayer();
        if (content.getMediaSessionPlayer() != videoPlayer.player) throw new AssertionError("PiP must own a session for other videos");
        videoMediaSession = new Object();
        if (content.getMediaSessionPlayer() != null) throw new AssertionError("PiP created an unwanted competing media session");
        videoMediaSession = null;
        embed = true;
        if (content.getMediaSessionPlayer() != null) throw new AssertionError("embedded pages have no player");
        System.out.println("PASS: 4 PiP session ownership states");
    }
}
'''.replace('METHOD', method.group(0).replace('androidx.media3.common.Player', 'Object'))
        with tempfile.TemporaryDirectory(prefix='pip-registration-') as folder:
            probe = pathlib.Path(folder) / 'PipRegistrationProbe.java'
            probe.write_text(program, encoding='utf-8')
            result = subprocess.run([str(JAVA / ('java.exe' if os.name == 'nt' else 'java')), str(probe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())

    def test_paused_playback_returns_to_the_foreground_before_sound_starts(self):
        """Android 17 silences background audio of an app without a foreground service."""
        source = SERVICE.read_text(encoding='utf-8')
        methods = []
        for name in ('static void ensureForegroundForPlayback()', 'private void promoteToForeground()'):
            match = re.search(re.escape(name) + r' \{.*?\n    \}', source, re.S)
            self.assertIsNotNone(match, name)
            methods.append(match.group(0))
        controller = SERVICE.with_name('MediaController.java').read_text(encoding='utf-8', errors='replace')
        resume = re.search(r'private boolean resumeAudio\(.*?\n    \}', controller, re.S).group(0)
        self.assertLess(resume.index('MusicPlayerService.ensureForegroundForPlayback();'), resume.index('audioPlayer.play();'))
        self.assertRegex(source, r'if \(!foregroundServiceIsStarted \|\| isPlaying\) \{\s*promoteToForeground\(\);')
        self.assertRegex(controller, r'AUDIOFOCUS_REQUEST_GRANTED\) \{\s*audioFocus = AUDIO_FOCUSED;\s*\} else \{[^}]*hasAudioFocus = 0;')
        program = '''
class MusicPlayerService {
    static class Build {
        static class VERSION { static int SDK_INT = 37; }
        static class VERSION_CODES { static final int S = 31; }
    }
    static class Notification {}
    static class FileLog { static int logged; static void e(Throwable t) { logged++; } }
    static class NotificationManager { void notify(int id, Notification n) { notified++; } }
    static final int ID_NOTIFICATION = 5;
    static final String NOTIFICATION_SERVICE = "notification";
    static int started, notified;
    static boolean refuse;
    static MusicPlayerService runningService;
    boolean foregroundServiceIsStarted;
    Notification lastNotification;
    Object getSystemService(String name) { return new NotificationManager(); }
    void startForeground(int id, Notification n) {
        if (refuse) throw new IllegalStateException("background start refused");
        started++;
    }
    METHODS
    static void check(boolean ok, String message) { if (!ok) throw new AssertionError(message); }
    public static void main(String[] args) {
        ensureForegroundForPlayback();
        runningService = new MusicPlayerService();
        ensureForegroundForPlayback();
        check(started == 0, "no service or no notification yet");
        runningService.lastNotification = new Notification();
        runningService.foregroundServiceIsStarted = true;
        ensureForegroundForPlayback();
        check(started == 1, "a demoted service must return to the foreground");
        refuse = true;
        ensureForegroundForPlayback();
        check(started == 1 && notified == 1 && FileLog.logged == 1, "a refused start must keep the controls");
        refuse = false;
        Build.VERSION.SDK_INT = 30;
        ensureForegroundForPlayback();
        check(started == 1, "older Android keeps upstream behavior");
        System.out.println("PASS: 5 foreground restoration states");
    }
}
'''.replace('METHODS', '\n    '.join(methods))
        with tempfile.TemporaryDirectory(prefix='foreground-') as folder:
            probe = pathlib.Path(folder) / 'MusicPlayerService.java'
            probe.write_text(program, encoding='utf-8')
            result = subprocess.run([str(JAVA / ('java.exe' if os.name == 'nt' else 'java')), str(probe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())

    def test_regular_video_controls_do_not_require_pip_permission(self):
        source = VIEWER.read_text(encoding='utf-8')
        predicate = re.search(r'final boolean useVideoMediaSession\s*=\s*(.*?);', source, re.S)
        if predicate:
            expression = predicate.group(1)
        else:
            # Upstream creates its video session only through this PiP branch.
            predicate = re.search(r'if \((PipUtils\.checkPermissions\(parentActivity\) == PipPermissions\.PIP_GRANTED_PIP)\)', source)
            self.assertIsNotNone(predicate, 'Video session registration policy was not found.')
            expression = predicate.group(1)
        program = '''
class VideoRegistrationProbe {
    static class Message {
        boolean video = true, secret;
        boolean isVideo() { return video; }
        boolean isSecretMedia() { return secret; }
    }
    static class PipPermissions { static final int PIP_GRANTED_PIP = 2; }
    static class PipUtils {
        static int permission;
        static int checkPermissions(Object context) { return permission; }
    }
    public static void main(String[] args) {
        boolean preview = false, livePhoto = false;
        java.util.List<Object> imagesArrLocals = new java.util.ArrayList<>();
        Message currentMessageObject = new Message();
        Object parentActivity = new Object();
        for (int permission : new int[] {1, -1, 2}) {
            PipUtils.permission = permission;
            boolean exposesSession = EXPRESSION;
            if (!exposesSession) {
                throw new AssertionError("Regular video has no media session with PiP permission " + permission);
            }
        }
        for (int exclusion = 0; exclusion < 6; exclusion++) {
            preview = exclusion == 0;
            livePhoto = exclusion == 1;
            imagesArrLocals.clear();
            if (exclusion == 2) imagesArrLocals.add(new Object());
            currentMessageObject = exclusion == 3 ? null : new Message();
            if (currentMessageObject != null) {
                currentMessageObject.video = exclusion != 4;
                currentMessageObject.secret = exclusion == 5;
            }
            boolean exposesSession = EXPRESSION;
            if (exposesSession) throw new AssertionError("Ineligible media exposed a session: " + exclusion);
        }
        System.out.println("PASS: normal video works with all PiP permissions; six private/non-video exclusions hold");
    }
}
'''.replace('EXPRESSION', expression)
        with tempfile.TemporaryDirectory(prefix='video-registration-') as folder:
            probe = pathlib.Path(folder) / 'VideoRegistrationProbe.java'
            probe.write_text(program, encoding='utf-8')
            result = subprocess.run([str(JAVA / ('java.exe' if os.name == 'nt' else 'java')), str(probe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())

    def test_only_one_playback_backend_across_android_and_xiaomi_versions(self):
        source = SERVICE.read_text(encoding='utf-8')
        expression = re.search(r'boolean supportLockScreenControls\s*=\s*(.*?);', source).group(1)
        program = '''
class RegistrationProbe {
    static class Build {
        static class VERSION { static int SDK_INT; }
        static class VERSION_CODES { static final int LOLLIPOP = 21; }
    }
    static class TextUtils {
        static boolean isEmpty(String value) { return value == null || value.isEmpty(); }
    }
    static class AndroidUtilities {
        static String property;
        static String getSystemProperty(String name) { return property; }
    }
    public static void main(String[] args) {
        int[][] cases = {{19, 0}, {19, 1}, {21, 0}, {21, 1}, {33, 1}, {34, 1}, {35, 1}, {36, 1}, {36, 0}, {37, 1}, {37, 0}};
        for (int[] item : cases) {
            Build.VERSION.SDK_INT = item[0];
            AndroidUtilities.property = item[1] == 0 ? "" : "14";
            boolean legacy = EXPRESSION;
            int backends = (legacy ? 1 : 0) + (item[0] >= 21 ? 1 : 0);
            if (backends != 1) {
                throw new AssertionError("SDK " + item[0] + ", Xiaomi=" + item[1]
                    + ": expected one playback backend, found " + backends);
            }
        }
        System.out.println("PASS: 11 Android/Xiaomi backend registration scenarios");
    }
}
'''.replace('EXPRESSION', expression)
        with tempfile.TemporaryDirectory(prefix='media-registration-') as folder:
            probe = pathlib.Path(folder) / 'RegistrationProbe.java'
            probe.write_text(program, encoding='utf-8')
            result = subprocess.run([str(JAVA / ('java.exe' if os.name == 'nt' else 'java')), str(probe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())


if __name__ == '__main__':
    unittest.main()
