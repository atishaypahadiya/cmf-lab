package com.cmflab.voicetracer;

import android.app.Activity;

/** Invisible. Android opens the microphone only for an app that is on screen, so the tile starts recording here. */
public final class StartActivity extends Activity {
    @Override
    protected void onResume() {
        super.onResume();
        if (Recorder.current == null) {
            startForegroundService(Recorder.intent(this, Recorder.START));
        }
        finish();
    }
}
