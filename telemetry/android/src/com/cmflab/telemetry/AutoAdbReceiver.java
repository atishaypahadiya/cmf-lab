package com.cmflab.telemetry;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.PowerManager;
import android.os.SystemClock;

/** Woken when Wi-Fi connects, and after a restart or update, which both forget what was asked of Android. */
public final class AutoAdbReceiver extends BroadcastReceiver {
    static final String WIFI = "com.cmflab.telemetry.WIFI";

    @Override
    public void onReceive(Context context, Intent intent) {
        AutoAdb auto = new AutoAdb(context);
        if (!WIFI.equals(intent.getAction())) {
            auto.arm();
            return;
        }
        PendingResult pending = goAsync();
        PowerManager.WakeLock awake = context.getSystemService(PowerManager.class)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "CmfTelemetry:auto-adb");
        awake.acquire(10_000);
        new Thread(() -> {
            try {
                SystemClock.sleep(AutoAdb.NETWORK_SETTLES_MS);
                new Reconnect(auto).connected();
            } finally {
                awake.release();
                pending.finish();
            }
        }, "auto-adb").start();
    }
}
