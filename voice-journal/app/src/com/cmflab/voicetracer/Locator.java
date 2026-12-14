package com.cmflab.voicetracer;

import android.content.Context;
import android.location.Location;
import android.location.LocationManager;
import android.location.LocationRequest;
import android.os.Build;
import android.os.CancellationSignal;
import android.os.Handler;
import android.os.Looper;

import java.util.function.Consumer;

/** One look for a position, at most ten seconds long, so the satellite receiver never stays on. */
final class Locator {
    private static final long LIMIT_MS = 10_000;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final CancellationSignal cancel = new CancellationSignal();
    private final Consumer<Location> done;
    private final Runnable giveUp = this::settle;
    private Location best;
    private boolean settled;

    /** Calls back once on the main thread, with null if no position was found. */
    Locator(Context context, Consumer<Location> done) {
        this.done = done;
        main.postDelayed(giveUp, LIMIT_MS);
        LocationManager manager = context.getSystemService(LocationManager.class);
        // Both at once: the fused position is usually ready at once and waits in case the satellites fail.
        look(context, manager, LocationManager.FUSED_PROVIDER, found -> best = best == null ? found : best);
        look(context, manager, LocationManager.GPS_PROVIDER, found -> {
            if (found != null) {
                best = found;
                settle();
            }
        });
    }

    private void look(Context context, LocationManager manager, String provider, Consumer<Location> found) {
        try {
            Consumer<Location> answer = location -> {
                if (!settled) {
                    found.accept(location);
                }
            };
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) {
                manager.getCurrentLocation(provider, cancel, context.getMainExecutor(), answer);
                return;
            }
            LocationRequest request = new LocationRequest.Builder(1000)
                    .setQuality(LocationRequest.QUALITY_HIGH_ACCURACY).setDurationMillis(LIMIT_MS).build();
            manager.getCurrentLocation(provider, request, cancel, context.getMainExecutor(), answer);
        } catch (SecurityException | IllegalArgumentException unavailable) {
            found.accept(null);
        }
    }

    /** End now with the best position so far. */
    void settle() {
        if (settled) {
            return;
        }
        settled = true;
        main.removeCallbacks(giveUp);
        cancel.cancel();
        done.accept(best);
    }
}
