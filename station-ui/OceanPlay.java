import android.media.AudioAttributes;
import android.media.MediaPlayer;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;

public class OceanPlay {
    private static float readVolume(String path, float fallback) {
        if (path == null || path.isEmpty()) {
            return fallback;
        }
        File f = new File(path);
        if (!f.isFile()) {
            return fallback;
        }
        try (BufferedReader br = new BufferedReader(new FileReader(f))) {
            String line = br.readLine();
            if (line == null) {
                return fallback;
            }
            int pct = Integer.parseInt(line.trim());
            if (pct < 0) pct = 0;
            if (pct > 200) pct = 200;
            return pct / 100.0f;
        } catch (Exception e) {
            return fallback;
        }
    }

    private static boolean isEnabled(String flagPath) {
        if (flagPath == null || flagPath.isEmpty()) {
            return true;
        }
        File f = new File(flagPath);
        if (!f.isFile()) {
            return false;
        }
        try (BufferedReader br = new BufferedReader(new FileReader(f))) {
            String line = br.readLine();
            return line != null && "1".equals(line.trim());
        } catch (Exception e) {
            return true;
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 1) {
            System.err.println("Usage: OceanPlay <audio-file> [volume-file] [flag-file]");
            System.exit(2);
        }
        String filePath = args[0];
        String volPath = args.length >= 2 ? args[1] : null;
        String flagPath = args.length >= 3 ? args[2] : null;

        File media = new File(filePath);
        if (!media.isFile()) {
            System.err.println("OceanPlay: file not found: " + filePath);
            System.exit(1);
        }

        final boolean[] errorOccurred = new boolean[]{false};
        MediaPlayer mp = new MediaPlayer();
        try {
            AudioAttributes attrs = new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                .build();
            mp.setAudioAttributes(attrs);
            mp.setOnErrorListener((player, what, extra) -> {
                System.err.println("OceanPlay: MediaPlayer error what=" + what + " extra=" + extra);
                errorOccurred[0] = true;
                return true;
            });
            mp.setDataSource(filePath);
            mp.setLooping(true);
            mp.prepare();

            float curVol = readVolume(volPath, 1.0f);
            float playerVol = Math.min(1.0f, curVol);
            mp.setVolume(playerVol, playerVol);
            mp.start();
            System.err.println("OceanPlay: playing " + filePath + " vol=" + curVol);

            while (!errorOccurred[0] && isEnabled(flagPath)) {
                Thread.sleep(250);
                float nextVol = readVolume(volPath, curVol);
                if (Math.abs(nextVol - curVol) >= 0.005f) {
                    curVol = nextVol;
                    float pv = Math.min(1.0f, curVol);
                    mp.setVolume(pv, pv);
                }
                if (!mp.isPlaying() && !errorOccurred[0]) {
                    break;
                }
            }
        } catch (InterruptedException ignored) {
            // Clean exit on signal
        } finally {
            try {
                if (mp.isPlaying()) {
                    mp.stop();
                }
            } catch (Exception ignored) {
            }
            try {
                mp.release();
            } catch (Exception ignored) {
            }
        }
        if (errorOccurred[0]) {
            System.exit(1);
        }
    }
}
