package com.cmflab.voicetracer;

import android.app.PendingIntent;
import android.content.Intent;
import android.os.Build;
import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

/** Starts and stops a recording from the quick settings, also on the lock screen. */
public final class RecordTile extends TileService {
    @Override
    public void onStartListening() {
        Tile tile = getQsTile();
        boolean on = Recorder.current != null;
        tile.setState(on ? Tile.STATE_ACTIVE : Tile.STATE_INACTIVE);
        tile.setSubtitle(on ? "Recording" : "Off");
        tile.updateTile();
    }

    @Override
    public void onClick() {
        if (Recorder.current != null) {
            startService(Recorder.intent(this, Recorder.STOP));
        } else {
            open(new Intent(this, StartActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        }
    }

    // Android 14 refuses the older form, and earlier versions lack the newer one.
    @SuppressWarnings("deprecation")
    private void open(Intent intent) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startActivityAndCollapse(PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_IMMUTABLE));
        } else {
            startActivityAndCollapse(intent);
        }
    }
}
