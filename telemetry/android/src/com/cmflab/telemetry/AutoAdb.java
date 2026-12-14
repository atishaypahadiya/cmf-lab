package com.cmflab.telemetry;

import android.Manifest;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.Log;

/** Turns wireless debugging back on after Wi-Fi returns. Android wakes the app for it, so nothing stays running. */
final class AutoAdb implements Reconnect.Phone {
    static final long NETWORK_SETTLES_MS = 3_000;
    private static final long REFUSAL_MS = 2_000;
    private static final long RECHECK_MS = 10 * 60_000;
    private static final int WATCH = 1, WATCH_NEXT = 2;
    static final int RECHECK = 3;
    private static final String SETTING = "adb_wifi_enabled", WANTED = "auto_adb", REFUSALS = "refusals",
            REFUSED_ON = "refused_on", WAKE = "wake";

    private final Context context;
    private final SharedPreferences saved;

    AutoAdb(Context context) {
        this.context = context;
        saved = context.getSharedPreferences("auto_adb", Context.MODE_PRIVATE);
    }

    boolean allowed() {
        return context.checkSelfPermission(Manifest.permission.WRITE_SECURE_SETTINGS)
                == PackageManager.PERMISSION_GRANTED;
    }

    void setWanted(boolean wanted) {
        saved.edit().putBoolean(WANTED, wanted).apply();
        if (wanted) {
            arm();
        } else {
            disarm();
        }
    }

    /** Start over: after a restart, an update, or Auto-ADB being switched on. */
    void arm() {
        if (!wanted()) {
            return;
        }
        watch(WATCH);
        awaitWifi();
    }

    void armIfNeeded() {
        JobScheduler jobs = context.getSystemService(JobScheduler.class);
        if (jobs.getPendingJob(WATCH) == null && jobs.getPendingJob(WATCH_NEXT) == null) {
            arm();
        }
    }

    /** A watch ends when it fires. The next one needs another id, since reusing it would stop the job now running. */
    void keepWatching(int finished) {
        if (wanted()) {
            watch(finished == WATCH ? WATCH_NEXT : WATCH);
        }
    }

    /** Android switches debugging off when Wi-Fi drops or roams, so this setting tells of both. */
    private void watch(int id) {
        context.getSystemService(JobScheduler.class).schedule(job(id)
                .addTriggerContentUri(new JobInfo.TriggerContentUri(Settings.Global.getUriFor(SETTING), 0))
                .setTriggerContentUpdateDelay(NETWORK_SETTLES_MS)
                .setTriggerContentMaxDelay(2 * NETWORK_SETTLES_MS)
                .build());
    }

    private JobInfo.Builder job(int id) {
        return new JobInfo.Builder(id, new ComponentName(context, AutoAdbJob.class));
    }

    private void disarm() {
        context.getSystemService(ConnectivityManager.class).unregisterNetworkCallback(wake());
        context.getSystemService(JobScheduler.class).cancelAll();
    }

    /** Fires at once if Wi-Fi is already connected. */
    @Override
    public void awaitWifi() {
        ConnectivityManager networks = context.getSystemService(ConnectivityManager.class);
        networks.unregisterNetworkCallback(wake());
        // Android drops a used wake-up seconds after it fires, and would take an identical new one with it.
        saved.edit().putInt(WAKE, (saved.getInt(WAKE, 0) + 1) % 1000).apply();
        networks.registerNetworkCallback(new NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(), wake());
    }

    @Override
    public void recheckLater() {
        context.getSystemService(JobScheduler.class).schedule(job(RECHECK).setMinimumLatency(RECHECK_MS).build());
    }

    private PendingIntent wake() {
        return PendingIntent.getBroadcast(context, saved.getInt(WAKE, 0),
                new Intent(context, AutoAdbReceiver.class).setAction(AutoAdbReceiver.WIFI),
                PendingIntent.FLAG_IMMUTABLE);
    }

    @Override
    public boolean wanted() {
        return saved.getBoolean(WANTED, true);
    }

    @SuppressWarnings("deprecation")
    private Network wifi() {
        ConnectivityManager networks = context.getSystemService(ConnectivityManager.class);
        for (Network network : networks.getAllNetworks()) {
            NetworkCapabilities about = networks.getNetworkCapabilities(network);
            if (about != null && about.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                    && about.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)) {
                return network;
            }
        }
        return null;
    }

    @Override
    public boolean onWifi() {
        return wifi() != null;
    }

    @Override
    public boolean debugging() {
        return Settings.Global.getInt(context.getContentResolver(), SETTING, 0) == 1;
    }

    @Override
    public int refusals() {
        return saved.getInt(REFUSALS, 0);
    }

    @Override
    public void setRefusals(int count) {
        saved.edit().putInt(REFUSALS, count).putLong(REFUSED_ON, networkId()).apply();
    }

    @Override
    public boolean sameNetwork() {
        return networkId() == saved.getLong(REFUSED_ON, 0);
    }

    /** Different for every connection, even to the same network. */
    private long networkId() {
        Network now = wifi();
        return now == null ? 0 : now.getNetworkHandle();
    }

    @Override
    public void enable() {
        if (!allowed()) {
            Log.w(TelemetryService.TAG, "Auto-ADB has no permission; run telemetry.py install");
            return;
        }
        Log.i(TelemetryService.TAG, "turning wireless debugging back on");
        Settings.Global.putInt(context.getContentResolver(), SETTING, 1);
    }

    @Override
    public void settle() {
        SystemClock.sleep(REFUSAL_MS);
    }
}
