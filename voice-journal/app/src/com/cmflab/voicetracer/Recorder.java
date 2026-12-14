package com.cmflab.voicetracer;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.location.LocationManager;
import android.media.MediaMetadataRetriever;
import android.media.MediaRecorder;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;
import android.os.VibrationAttributes;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.service.quicksettings.TileService;
import android.util.Log;
import android.widget.Toast;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.time.Instant;
import java.time.ZoneId;
import java.time.temporal.ChronoUnit;

/** Records in the background, and keeps running with the screen off. Everything here is on the main thread. */
public final class Recorder extends Service {
    static final String START = "start", STOP = "stop", PAUSE = "pause";
    static final String TAG = "VoiceTracer";
    private static final String CHANNEL = "recording";

    /** The recording in progress, or null. */
    static Take current;
    /** Set by the screen while it is visible. */
    static Runnable onChange;
    private static int saving;

    private Inbox inbox;
    private PowerManager.WakeLock awake;
    private final BroadcastReceiver shutdown = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            stopAtOnce();
        }
    };

    /** One recording, from its first second until it is in the inbox. */
    static final class Take {
        final long startedAt;
        final String name;
        final MediaRecorder recorder;
        Locator locator;
        Location fix;
        boolean located, stopped, paused;
        private long ranMs, resumedAt;

        private Take(long startedAt, MediaRecorder recorder) {
            this.startedAt = startedAt;
            this.name = Inbox.name(startedAt);
            this.recorder = recorder;
        }

        long elapsedMs() {
            return ranMs + (paused || stopped ? 0 : SystemClock.elapsedRealtime() - resumedAt);
        }

        private void hold() {
            ranMs = elapsedMs();
        }
    }

    static Inbox inbox(Context context) {
        return new Inbox(context.getExternalFilesDir("inbox"));
    }

    static Intent intent(Context context, String action) {
        return new Intent(context, Recorder.class).setAction(action);
    }

    @Override
    public void onCreate() {
        inbox = inbox(this);
        recover(this);
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "Recording", NotificationManager.IMPORTANCE_LOW));
        awake = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "VoiceTracer:record");
        registerReceiver(shutdown, new IntentFilter(Intent.ACTION_SHUTDOWN));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? "" : String.valueOf(intent.getAction());
        if (action.equals(START) && current == null) {
            startRecording();
        } else if (action.equals(STOP)) {
            stopRecording();
        } else if (action.equals(PAUSE) && current != null) {
            togglePause(current);
        }
        stopIfIdle();
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        stopAtOnce();
        unregisterReceiver(shutdown);
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void startRecording() {
        int types = ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) {
            types |= ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION;
        }
        long startedAt = inbox.free(System.currentTimeMillis());
        MediaRecorder recorder = recorder();
        File file = inbox.recording(Inbox.name(startedAt));
        try {
            startForeground(1, notification("Recording"), types);
            recorder.setAudioSource(MediaRecorder.AudioSource.MIC);
            recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
            recorder.setAudioChannels(1);
            recorder.setAudioSamplingRate(44_100);
            recorder.setAudioEncodingBitRate(64_000);
            recorder.setOutputFile(file);
            recorder.setOnErrorListener((failed, what, extra) -> stopRecording());
            recorder.prepare();
            recorder.start();
        } catch (IOException | RuntimeException error) {
            Log.e(TAG, "cannot record", error);
            recorder.release();
            file.delete();
            Toast.makeText(this, "Could not start recording", Toast.LENGTH_LONG).show();
            return;
        }
        Take take = new Take(startedAt, recorder);
        take.resumedAt = SystemClock.elapsedRealtime();
        current = take;
        awake.acquire();
        buzz(VibrationEffect.createOneShot(50, 255));
        take.locator = new Locator(this, fix -> {
            take.fix = fix;
            take.located = true;
            if (take.stopped) {
                save(take);
            }
            changed();
        });
        changed();
    }

    @SuppressWarnings("deprecation")
    private MediaRecorder recorder() {
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.S ? new MediaRecorder(this) : new MediaRecorder();
    }

    private void togglePause(Take take) {
        if (take.paused) {
            take.recorder.resume();
            take.resumedAt = SystemClock.elapsedRealtime();
        } else {
            take.recorder.pause();
            take.hold();
        }
        take.paused = !take.paused;
        getSystemService(NotificationManager.class).notify(1, notification(take.paused ? "Paused" : "Recording"));
        changed();
    }

    private void stopRecording() {
        Take take = current;
        if (take == null) {
            return;
        }
        current = null;
        take.hold();
        take.stopped = true;
        saving++;
        boolean recorded = true;
        try {
            take.recorder.stop();
        } catch (RuntimeException nothingRecorded) {
            recorded = false;
        }
        take.recorder.release();
        awake.release();
        buzz(VibrationEffect.createWaveform(new long[]{0, 35, 90, 35}, -1));
        if (!recorded) {
            inbox.recording(take.name).delete();
            saving--;
            take.stopped = false;
            take.locator.settle();
            stopIfIdle();
        } else if (take.located) {
            save(take);
        } else {
            // A short recording can end before the position is known, which takes ten seconds at most.
            getSystemService(NotificationManager.class).notify(1, notification("Finding your position"));
        }
        changed();
    }

    /** Stop and save without waiting for a position, because there may be no time left. */
    private void stopAtOnce() {
        Take take = current;
        stopRecording();
        if (take != null) {
            take.locator.settle();
        }
    }

    private void save(Take take) {
        saving--;
        try {
            inbox.commit(take.name, details(take.startedAt, take.elapsedMs(), take.fix));
        } catch (IOException | JSONException error) {
            // The sound stays behind as a .tmp file, which recover() picks up next time.
            Log.e(TAG, "not saved yet", error);
        }
        stopIfIdle();
    }

    private void stopIfIdle() {
        if (current == null && saving == 0) {
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        }
    }

    private static String details(long startedAt, long ranMs, Location fix) throws JSONException {
        JSONObject details = new JSONObject()
                .put("timestamp_utc", Instant.ofEpochMilli(startedAt).truncatedTo(ChronoUnit.SECONDS).toString())
                .put("timezone", ZoneId.systemDefault().getId())
                .put("duration_sec", Math.round(ranMs / 100.0) / 10.0);
        for (String name : new String[]{"lat", "lon", "altitude_m", "accuracy_m", "source"}) {
            details.put(name, JSONObject.NULL);
        }
        if (fix != null) {
            details.put("lat", fix.getLatitude()).put("lon", fix.getLongitude()).put("source", fix.getProvider());
            if (fix.hasAltitude()) {
                details.put("altitude_m", Math.round(fix.getAltitude() * 10) / 10.0);
            }
            if (fix.hasAccuracy()) {
                details.put("accuracy_m", Math.round(fix.getAccuracy() * 10) / 10.0);
            }
        }
        return details.toString();
    }

    /** Finish recordings that a crash left complete but not yet named. */
    static void recover(Context context) {
        if (current != null || saving > 0) {
            return;
        }
        Inbox inbox = inbox(context);
        for (String name : inbox.unfinished()) {
            try (MediaMetadataRetriever reader = new MediaMetadataRetriever()) {
                reader.setDataSource(inbox.recording(name).getPath());
                String length = reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION);
                if (length != null) {
                    inbox.commit(name, details(Inbox.millis(name), Long.parseLong(length), null));
                }
            } catch (IOException | JSONException | RuntimeException unreadable) {
                Log.w(TAG, name + " cannot be recovered", unreadable);
            }
        }
    }

    private void buzz(VibrationEffect effect) {
        Vibrator vibrator = getSystemService(Vibrator.class);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            vibrator.vibrate(effect, VibrationAttributes.createForUsage(VibrationAttributes.USAGE_HARDWARE_FEEDBACK));
        } else {
            vibrator.vibrate(effect);
        }
    }

    private void changed() {
        TileService.requestListeningState(this, new ComponentName(this, RecordTile.class));
        if (onChange != null) {
            onChange.run();
        }
    }

    private Notification notification(String text) {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = new Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.mark)
                .setContentTitle(text).setContentIntent(open).setOngoing(true);
        if (!text.startsWith("Finding")) {
            PendingIntent stop = PendingIntent.getService(this, 0, intent(this, STOP), PendingIntent.FLAG_IMMUTABLE);
            builder.addAction(new Notification.Action.Builder(null, "Stop", stop).build());
        }
        return builder.build();
    }
}
