package com.cmflab.voicetracer;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.view.View;

/** The one red thing on the screen. */
final class RecordButton extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

    RecordButton(Context context) {
        super(context);
        setClickable(true);
        setFocusable(true);
    }

    @Override
    protected void onDraw(Canvas canvas) {
        float middle = getWidth() / 2f;
        paint.setColor(isPressed() ? 0xFFA80E0A : 0xFFE5140F);
        canvas.drawCircle(middle, middle, middle, paint);
        if (Recorder.current != null) {
            float half = middle * 0.3f;
            paint.setColor(Color.BLACK);
            canvas.drawRect(middle - half, middle - half, middle + half, middle + half, paint);
        }
    }

    @Override
    protected void drawableStateChanged() {
        super.drawableStateChanged();
        invalidate();
    }

    @Override
    public CharSequence getAccessibilityClassName() {
        return android.widget.Button.class.getName();
    }
}
