package com.cmflab.telemetry;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.Process;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;
import android.util.Log;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileWriter;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.function.Consumer;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Answers the Mac over a socket that only adb can open, and saves stamps. Stops itself when unused. */
public final class TelemetryService extends Service {
    static final String STAMP = "stamp";
    static final String TAG = "CmfTelemetry";
    private static final String SOCKET = "cmf_telemetry", CHANNEL = "telemetry";
    private static final long IDLE_MS = 30_000;
    private static final int STAMP_SECONDS = 30;
    // A cold start needs this long outdoors; after it, a Wi-Fi based position is better than none.
    private static final int SATELLITE_SECONDS = 20;

    /** Set by the screen while it is visible, and called on the main thread. */
    static Consumer<String> onStampResult;
    static boolean stamping;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable stopWhenIdle = this::stopSelf;
    private Receiver receiver;
    private LocalServerSocket server;
    private int busy;

    static File log(Context context) {
        return new File(context.getExternalFilesDir(null), "stamps.jsonl");
    }

    @Override
    public void onCreate() {
        receiver = new Receiver(this);
        new AutoAdb(this).armIfNeeded();
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "Telemetry", NotificationManager.IMPORTANCE_LOW));
        try {
            server = new LocalServerSocket(SOCKET);
            new Thread(this::accept, "accept").start();
        } catch (IOException error) {
            Log.e(TAG, "cannot listen", error);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        startForeground(1, notification("Ready for your Mac"), ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION);
        main.removeCallbacks(stopWhenIdle);
        if (intent != null && STAMP.equals(intent.getAction()) && !stamping) {
            stamping = true;
            begin();
            new Thread(this::saveStamp, "stamp").start();
        } else if (busy == 0) {
            main.postDelayed(stopWhenIdle, IDLE_MS);
        }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        main.removeCallbacks(stopWhenIdle);
        if (server != null) {
            try {
                // close() alone leaves accept() blocked and the name taken.
                Os.shutdown(server.getFileDescriptor(), OsConstants.SHUT_RDWR);
                server.close();
            } catch (ErrnoException | IOException ignored) {
                Log.w(TAG, "socket was already closed");
            }
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private Notification notification(String text) {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.mark).setContentTitle("Telemetry")
                .setContentText(text).setContentIntent(open).setOngoing(true).build();
    }

    /** Keeps the service alive and the satellite receiver on until end(). */
    private void begin() {
        main.post(() -> {
            busy++;
            main.removeCallbacks(stopWhenIdle);
        });
        receiver.acquire();
    }

    private void end() {
        receiver.release();
        main.post(() -> {
            if (--busy == 0) {
                main.postDelayed(stopWhenIdle, IDLE_MS);
            }
        });
    }

    private void accept() {
        while (true) {
            try {
                LocalSocket client = server.accept();
                int uid = client.getPeerCredentials().getUid();
                // Any app may connect to this name, so let in only adb.
                if (uid != Process.SHELL_UID && uid != Process.ROOT_UID) {
                    client.close();
                    continue;
                }
                new Thread(() -> serve(client), "client").start();
            } catch (IOException closed) {
                return;
            }
        }
    }

    private void serve(LocalSocket client) {
        begin();
        try (client) {
            String request = new BufferedReader(new InputStreamReader(client.getInputStream())).readLine();
            OutputStream out = client.getOutputStream();
            if (request != null && request.startsWith("GET /stream ")) {
                header(out, "200 OK");
                while (true) {
                    send(out, receiver.packet());
                    SystemClock.sleep(1000);
                }
            } else if (request != null && request.startsWith("GET /stamp")) {
                Matcher wait = Pattern.compile("[?&]wait=(\\d{1,3}) ").matcher(request);
                JSONObject stamp = waitForFix(wait.find() ? Integer.parseInt(wait.group(1)) : STAMP_SECONDS);
                header(out, "200 OK");
                send(out, stamp);
            } else {
                header(out, "404 Not Found");
            }
        } catch (IOException gone) {
            Log.i(TAG, "client left");
        } catch (JSONException error) {
            Log.e(TAG, "cannot build a packet", error);
        } finally {
            end();
        }
    }

    private static void header(OutputStream out, String status) throws IOException {
        out.write(("HTTP/1.1 " + status + "\r\nContent-Type: application/x-ndjson\r\nConnection: close\r\n\r\n")
                .getBytes(StandardCharsets.UTF_8));
    }

    private static void send(OutputStream out, JSONObject packet) throws IOException {
        out.write((packet + "\n").getBytes(StandardCharsets.UTF_8));
    }

    private JSONObject waitForFix(int seconds) throws JSONException {
        for (int tenths = 0; tenths < seconds * 10; tenths++) {
            if (receiver.hasSatelliteFix() || tenths >= SATELLITE_SECONDS * 10 && receiver.hasAnyFix()) {
                break;
            }
            SystemClock.sleep(100);
        }
        return receiver.packet();
    }

    private void saveStamp() {
        String result;
        try {
            JSONObject packet = waitForFix(STAMP_SECONDS);
            if (packet.isNull("fix")) {
                result = "No position found. Try again under open sky.";
            } else {
                packet.put("id", UUID.randomUUID().toString());
                try (FileWriter file = new FileWriter(log(this), true)) {
                    file.write(packet + "\n");
                }
                long accuracy = Math.round(packet.getJSONObject("fix").optDouble("accuracy_m", 0));
                result = "Saved, accurate to " + accuracy + " m";
            }
        } catch (IOException | JSONException error) {
            Log.e(TAG, "stamp not saved", error);
            result = "Could not save the stamp";
        } finally {
            end();
        }
        String text = result;
        main.post(() -> {
            stamping = false;
            getSystemService(NotificationManager.class).notify(1, notification(text));
            if (onStampResult != null) {
                onStampResult.accept(text);
            }
        });
    }
}
