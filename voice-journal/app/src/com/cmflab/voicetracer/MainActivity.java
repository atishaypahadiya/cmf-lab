package com.cmflab.voicetracer;

import android.Manifest;
import android.app.Activity;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.location.Location;
import android.location.LocationManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Locale;

public final class MainActivity extends Activity {
    private static final int QUIET = 0xFF8C8C8C;
    private static final DateTimeFormatter CLOCK = DateTimeFormatter.ofPattern("EEE d MMM  HH:mm", Locale.ENGLISH);

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable tick = this::tick;
    private TextView timer, clock, queue, position, pause;
    private WaveView wave;
    private RecordButton record;
    private Locator look;
    private Location seen;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Recorder.recover(this);
        timer = text(0, Color.WHITE);
        // Eight monospace characters, each 0.6 of the text size wide, across three quarters of the screen.
        timer.setTextSize(TypedValue.COMPLEX_UNIT_PX, getResources().getDisplayMetrics().widthPixels * 0.75f / 4.8f);
        clock = text(14, QUIET);
        queue = text(13, QUIET);
        TextView format = text(13, QUIET);
        format.setText("M4A · 64 kbps");
        position = text(13, QUIET);
        wave = new WaveView(this);
        record = new RecordButton(this);
        record.setOnClickListener(view -> toggle());
        pause = text(16, Color.WHITE);
        pause.setOnClickListener(view -> startService(Recorder.intent(this, Recorder.PAUSE)));

        LinearLayout status = new LinearLayout(this);
        queue.setGravity(Gravity.START);
        position.setGravity(Gravity.END);
        for (TextView part : new TextView[]{queue, format, position}) {
            status.addView(part, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }

        LinearLayout face = new LinearLayout(this);
        face.setOrientation(LinearLayout.VERTICAL);
        face.setGravity(Gravity.CENTER_HORIZONTAL);
        face.setPadding(dp(24), dp(72), dp(24), dp(40));
        face.addView(timer, wide(LinearLayout.LayoutParams.WRAP_CONTENT, 0));
        face.addView(clock, wide(LinearLayout.LayoutParams.WRAP_CONTENT, 8));
        LinearLayout.LayoutParams middle = wide(0, 32);
        middle.weight = 1;
        middle.bottomMargin = dp(32);
        face.addView(wave, middle);
        face.addView(status, wide(LinearLayout.LayoutParams.WRAP_CONTENT, 0));
        LinearLayout.LayoutParams round = new LinearLayout.LayoutParams(dp(88), dp(88));
        round.topMargin = dp(56);
        face.addView(record, round);
        LinearLayout.LayoutParams under = new LinearLayout.LayoutParams(dp(120), dp(48));
        under.topMargin = dp(16);
        face.addView(pause, under);

        FrameLayout screen = new FrameLayout(this);
        screen.setBackgroundColor(Color.BLACK);
        screen.setFitsSystemWindows(true);
        screen.addView(face);
        setContentView(screen);
    }

    private int dp(int size) {
        return Math.round(size * getResources().getDisplayMetrics().density);
    }

    private LinearLayout.LayoutParams wide(int height, int above) {
        LinearLayout.LayoutParams layout = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, height);
        layout.topMargin = dp(above);
        return layout;
    }

    private TextView text(int size, int color) {
        TextView view = new TextView(this);
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP, size);
        view.setTextColor(color);
        view.setTypeface(Typeface.MONOSPACE);
        view.setGravity(Gravity.CENTER);
        view.setSingleLine();
        return view;
    }

    @Override
    protected void onResume() {
        super.onResume();
        Recorder.onChange = this::show;
        if (granted(Manifest.permission.ACCESS_FINE_LOCATION) && Recorder.current == null) {
            look = new Locator(this, found -> {
                seen = found;
                show();
            });
        }
        tick();
    }

    @Override
    protected void onPause() {
        super.onPause();
        Recorder.onChange = null;
        main.removeCallbacks(tick);
        if (look != null) {
            look.settle();
            look = null;
        }
    }

    private void tick() {
        show();
        Recorder.Take take = Recorder.current;
        // On the second while recording, so that the timer never skips one.
        main.postDelayed(tick, take == null || take.paused ? 1000 : 1000 - take.elapsedMs() % 1000);
    }

    private void show() {
        Recorder.Take take = Recorder.current;
        long seconds = take == null ? 0 : take.elapsedMs() / 1000;
        timer.setText(String.format(Locale.ROOT, "%02d:%02d:%02d", seconds / 3600, seconds / 60 % 60, seconds % 60));
        timer.setTextColor(take != null && take.paused ? QUIET : Color.WHITE);
        clock.setText(CLOCK.format(LocalDateTime.now()));
        queue.setText(String.format(Locale.ROOT, "%02d QUEUED", Recorder.inbox(this).queued()));
        Location fix = take == null ? seen : take.fix;
        position.setText(fix == null ? "NO FIX"
                : LocationManager.GPS_PROVIDER.equals(fix.getProvider()) ? "GPS LOCK" : "FUSED FIX");
        position.setTextColor(fix == null ? QUIET : Color.WHITE);
        pause.setVisibility(take == null ? View.INVISIBLE : View.VISIBLE);
        pause.setText(take != null && take.paused ? "Resume" : "Pause");
        record.setContentDescription(take == null ? "Record" : "Stop");
        record.invalidate();
        wave.invalidate();
    }

    private boolean granted(String permission) {
        return checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    private void toggle() {
        if (!granted(Manifest.permission.RECORD_AUDIO)) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO, Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.POST_NOTIFICATIONS}, 1);
        } else if (Recorder.current == null) {
            startForegroundService(Recorder.intent(this, Recorder.START));
        } else {
            startService(Recorder.intent(this, Recorder.STOP));
        }
    }
}
