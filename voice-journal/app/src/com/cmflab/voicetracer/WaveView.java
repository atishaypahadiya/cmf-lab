package com.cmflab.voicetracer;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.os.SystemClock;
import android.view.View;

/** The last few seconds of sound as hairlines, newest on the right. */
final class WaveView extends View {
    private static final int STEP_MS = 40;
    private final Paint line = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float gap = 3 * getResources().getDisplayMetrics().density;
    private float[] levels = new float[0];
    private long count, nextAt;
    private Recorder.Take shown;

    WaveView(Context context) {
        super(context);
        line.setStrokeWidth(getResources().getDisplayMetrics().density);
    }

    @Override
    protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
        levels = new float[(int) (width / gap) + 2];
        count = 0;
    }

    @Override
    protected void onDraw(Canvas canvas) {
        Recorder.Take take = Recorder.current;
        long now = SystemClock.uptimeMillis();
        if (take != shown) {
            shown = take;
            count = 0;
            nextAt = now;
        }
        float middle = getHeight() / 2f;
        line.setColor(0xFF333333);
        canvas.drawLine(0, middle, getWidth(), middle, line);
        if (take == null) {
            return;
        }
        if (take.paused) {
            nextAt = now;
        } else if (now >= nextAt) {
            // The loudest sample since the last call, spread so that quiet speech still shows.
            float level = (float) Math.sqrt(take.recorder.getMaxAmplitude() / 32767f);
            levels[(int) (count++ % levels.length)] = level;
            nextAt = Math.max(nextAt + STEP_MS, now);
        }
        float slide = take.paused ? 0 : gap * (1 - Math.min(1f, (nextAt - now) / (float) STEP_MS));
        line.setColor(take.paused ? 0xFF8C8C8C : Color.WHITE);
        for (int back = 0; back < Math.min(count, levels.length); back++) {
            float x = getWidth() - back * gap - slide;
            float tall = Math.max(line.getStrokeWidth(),
                    levels[(int) ((count - 1 - back) % levels.length)] * middle);
            canvas.drawLine(x, middle - tall, x, middle + tall, line);
        }
        if (!take.paused) {
            postInvalidateOnAnimation();
        }
    }
}
