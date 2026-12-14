package com.cmflab.voicetracer;

import android.content.Context;
import android.location.Location;
import android.location.LocationManager;
import android.os.Handler;
import android.os.Looper;

import java.util.function.Consumer;

/** Stands in for the satellite receiver in demo builds: always finds the same public place, and looks nowhere. */
final class Locator {
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Consumer<Location> done;
    private final Runnable found = this::settle;
    private boolean settled;

    Locator(Context context, Consumer<Location> done) {
        this.done = done;
        main.postDelayed(found, 1500);
    }

    void settle() {
        if (settled) {
            return;
        }
        settled = true;
        main.removeCallbacks(found);
        Location place = new Location(LocationManager.GPS_PROVIDER);
        place.setLatitude(37.7749);
        place.setLongitude(-122.4194);
        place.setAltitude(16);
        place.setAccuracy(4);
        done.accept(place);
    }
}
