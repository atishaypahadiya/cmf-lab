package com.cmflab.telemetry;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.ViewGroup.LayoutParams;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.Switch;
import android.widget.TextView;

import java.io.IOException;
import java.nio.file.Files;
import java.util.stream.Stream;

/** One button that saves where you are, for use away from the Mac. */
public final class MainActivity extends Activity {
    private TextView button, status;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        button = text(28, Color.WHITE);
        button.setOnClickListener(view -> stamp());
        status = text(16, 0xFF8C8C8C);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setGravity(Gravity.CENTER);
        page.setBackgroundColor(Color.BLACK);
        page.addView(button, new LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));
        page.addView(status, new LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));

        AutoAdb auto = new AutoAdb(this);
        auto.armIfNeeded();
        Switch toggle = new Switch(this);
        toggle.setText("Auto-ADB");
        toggle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        toggle.setTextColor(Color.WHITE);
        toggle.setThumbTintList(ColorStateList.valueOf(Color.WHITE));
        toggle.setTrackTintList(new ColorStateList(
                new int[][]{{android.R.attr.state_checked}, {}}, new int[]{0xFF8C8C8C, 0xFF333333}));
        toggle.setChecked(auto.wanted());
        toggle.setOnCheckedChangeListener((view, on) -> auto.setWanted(on));

        FrameLayout screen = new FrameLayout(this);
        screen.setBackgroundColor(Color.BLACK);
        screen.setFitsSystemWindows(true);
        screen.addView(page);
        FrameLayout.LayoutParams bottom = new FrameLayout.LayoutParams(
                LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT, Gravity.BOTTOM);
        bottom.setMargins(72, 0, 72, 96);
        screen.addView(toggle, bottom);
        setContentView(screen);
    }

    private TextView text(int size, int color) {
        TextView view = new TextView(this);
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP, size);
        view.setTextColor(color);
        view.setGravity(Gravity.CENTER);
        view.setPadding(48, 48, 48, 48);
        return view;
    }

    @Override
    protected void onResume() {
        super.onResume();
        TelemetryService.onStampResult = this::show;
        show(TelemetryService.stamping ? "Finding your position" : saved());
    }

    @Override
    protected void onPause() {
        super.onPause();
        TelemetryService.onStampResult = null;
    }

    private void show(String text) {
        button.setText("Drop stamp");
        button.setEnabled(!TelemetryService.stamping);
        button.setAlpha(TelemetryService.stamping ? 0.5f : 1);
        status.setText(text);
    }

    private String saved() {
        long count = 0;
        try (Stream<String> lines = Files.lines(TelemetryService.log(this).toPath())) {
            count = lines.count();
        } catch (IOException | java.io.UncheckedIOException none) {
            return "No stamps yet";
        }
        return count == 1 ? "1 stamp saved" : count + " stamps saved";
    }

    private void stamp() {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.POST_NOTIFICATIONS}, 1);
            return;
        }
        startForegroundService(new Intent(this, TelemetryService.class).setAction(TelemetryService.STAMP));
        button.setEnabled(false);
        button.setAlpha(0.5f);
        status.setText("Finding your position");
    }
}
