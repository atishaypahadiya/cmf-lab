package com.cmflab.magscan;

import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Process;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.function.Consumer;

/**
 * Sends sensor readings to the Mac over a socket that only adb can open. The sensors run only while it listens.
 * The Mac sends one line, the wanted magnetometer period in microseconds (0 for the fastest), and gets one line
 * of JSON about the phone, then 41-byte records: type, sensor time, send time (ns since boot), six floats.
 * Any line after that is a screen brightness from 0 to 1.
 */
final class Streamer implements SensorEventListener {
    static final String SOCKET = "cmf_mag", TAG = "CmfMag";
    private final SensorManager sensors;
    private final Sensor magnet, turn;
    private final int width, height;
    private final float dpi;
    private final Consumer<Float> light;
    private final ByteBuffer record = ByteBuffer.allocate(41);
    private LocalServerSocket server;
    private volatile LocalSocket listener;
    private HandlerThread thread;
    private volatile OutputStream out;
    /** Field strength in microtesla without the phone's own magnetism, or NaN while nobody listens. */
    volatile float strength = Float.NaN;

    Streamer(SensorManager sensors, int width, int height, float dpi, Consumer<Float> light) {
        this.sensors = sensors;
        this.width = width;
        this.height = height;
        this.dpi = dpi;
        this.light = light;
        magnet = sensors.getDefaultSensor(Sensor.TYPE_MAGNETIC_FIELD_UNCALIBRATED);
        turn = sensors.getDefaultSensor(Sensor.TYPE_GAME_ROTATION_VECTOR);
    }

    void open() {
        thread = new HandlerThread("sensors", Process.THREAD_PRIORITY_URGENT_DISPLAY);
        thread.start();
        try {
            server = new LocalServerSocket(SOCKET);
            new Thread(() -> accept(server), "accept").start();
        } catch (IOException error) {
            Log.e(TAG, "cannot listen", error);
        }
    }

    void close() {
        sensors.unregisterListener(this);
        strength = Float.NaN;
        thread.quitSafely();
        hangUp();
        if (server != null) {
            try {
                // close() alone leaves accept() blocked and the name taken.
                Os.shutdown(server.getFileDescriptor(), OsConstants.SHUT_RDWR);
                server.close();
            } catch (ErrnoException | IOException ignored) {
                Log.w(TAG, "socket was already closed");
            }
            server = null;
        }
    }

    /** Otherwise the Mac takes the silence for a stall and waits. */
    private void hangUp() {
        LocalSocket listener = this.listener;
        if (listener != null) {
            try {
                listener.shutdownInput();
                listener.shutdownOutput();
            } catch (IOException ignored) {
                Log.w(TAG, "the Mac had already gone");
            }
        }
    }

    private void accept(LocalServerSocket server) {
        while (true) {
            try (LocalSocket client = server.accept()) {
                int uid = client.getPeerCredentials().getUid();
                // Any app may connect to this name, so let in only adb.
                if (uid == Process.SHELL_UID || uid == Process.ROOT_UID) {
                    listener = client;
                    serve(client);
                }
            } catch (IOException closed) {
                if (this.server != server) {
                    return;
                }
            }
        }
    }

    private void serve(LocalSocket client) throws IOException {
        BufferedReader in = new BufferedReader(new InputStreamReader(client.getInputStream()));
        String period = in.readLine();
        if (period == null || !period.matches("\\d{1,7}")) {
            return;
        }
        OutputStream out = client.getOutputStream();
        try {
            out.write((new JSONObject().put("chip", magnet.getName()).put("vendor", magnet.getVendor())
                    .put("range_ut", magnet.getMaximumRange()).put("resolution_ut", magnet.getResolution())
                    .put("min_period_us", magnet.getMinDelay())
                    .put("screen_px", new JSONArray().put(width).put(height)).put("dpi", dpi)
                    .put("tag_px", Board.SIDE * Board.cell(width, height))
                    .put("apart_px", Board.APART * Board.cell(width, height)) + "\n")
                    .getBytes(StandardCharsets.UTF_8));
        } catch (JSONException impossible) {
            throw new IOException(impossible);
        }
        this.out = out;
        Handler handler = new Handler(thread.getLooper());
        int wanted = Integer.parseInt(period);
        sensors.registerListener(this, magnet, wanted == 0 ? SensorManager.SENSOR_DELAY_FASTEST : wanted, 0, handler);
        sensors.registerListener(this, turn, 5000, 0, handler);
        try {
            String level;
            while ((level = in.readLine()) != null) {
                if (level.matches("[01](\\.\\d{1,3})?")) {
                    light.accept(Math.min(1f, Float.parseFloat(level)));
                }
            }
        } finally {
            sensors.unregisterListener(this);
            this.out = null;
            strength = Float.NaN;
        }
    }

    @Override
    public void onSensorChanged(SensorEvent event) {
        OutputStream out = this.out;
        if (out == null) {
            return;
        }
        boolean field = event.sensor.getType() == Sensor.TYPE_MAGNETIC_FIELD_UNCALIBRATED;
        record.clear();
        record.put((byte) (field ? 'M' : 'R')).putLong(event.timestamp).putLong(SystemClock.elapsedRealtimeNanos());
        for (int i = 0; i < 6; i++) {
            record.putFloat(i < event.values.length ? event.values[i] : 0);
        }
        if (field) {
            float[] v = event.values;
            strength = (float) Math.sqrt(Math.pow(v[0] - v[3], 2) + Math.pow(v[1] - v[4], 2)
                    + Math.pow(v[2] - v[5], 2));
        }
        try {
            out.write(record.array());
        } catch (IOException gone) {
            this.out = null;
            sensors.unregisterListener(this);
        }
    }

    @Override
    public void onAccuracyChanged(Sensor sensor, int accuracy) {
    }
}
