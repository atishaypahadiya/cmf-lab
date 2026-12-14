package com.cmflab.magscan;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Rect;
import android.graphics.Typeface;
import android.hardware.SensorManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.TextView;

import java.util.Locale;

/** The board of tags the Mac's camera follows. Readings stop when this leaves the screen. */
public final class MainActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable refresh = this::refresh;
    private TextView reading;
    private Streamer streamer;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Rect panel = getWindowManager().getMaximumWindowMetrics().getBounds();
        streamer = new Streamer(getSystemService(SensorManager.class), panel.width(), panel.height(),
                getResources().getDisplayMetrics().xdpi,
                level -> main.post(() -> light(level)));

        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        WindowManager.LayoutParams window = getWindow().getAttributes();
        // Never automatic, because the screen's own current is magnetic too.
        window.screenBrightness = 0.4f;
        window.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS;
        getWindow().setAttributes(window);

        reading = new TextView(this);
        reading.setTypeface(Typeface.MONOSPACE);
        reading.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        reading.setTextColor(0xFF8C8C8C);
        FrameLayout screen = new FrameLayout(this);
        screen.setBackgroundColor(Color.BLACK);
        screen.addView(new Board(this));
        FrameLayout.LayoutParams bottom = new FrameLayout.LayoutParams(FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        bottom.bottomMargin = 32;
        screen.addView(reading, bottom);
        setContentView(screen);
        WindowInsetsController bars = getWindow().getInsetsController();
        bars.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
        bars.hide(WindowInsets.Type.systemBars());
    }

    @Override
    protected void onStart() {
        super.onStart();
        streamer.open();
        refresh();
    }

    @Override
    protected void onStop() {
        super.onStop();
        streamer.close();
        main.removeCallbacks(refresh);
    }

    private void light(float level) {
        WindowManager.LayoutParams window = getWindow().getAttributes();
        window.screenBrightness = level;
        getWindow().setAttributes(window);
    }

    private void refresh() {
        float strength = streamer.strength;
        reading.setText(Float.isNaN(strength) ? "Waiting for the Mac"
                : String.format(Locale.ROOT, "|B| %6.1f µT", strength));
        main.postDelayed(refresh, 200);
    }
}
