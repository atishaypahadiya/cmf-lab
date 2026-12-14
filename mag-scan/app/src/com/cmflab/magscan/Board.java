package com.cmflab.magscan;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.view.View;

/** AprilTags 25h9 numbers 0 and 1, one above the other, as large as the screen allows. */
final class Board extends View {
    private static final String[][] TAGS = {
        {
            "0000000",
            "0100010",
            "0111110",
            "0010010",
            "0110100",
            "0101010",
            "0000000",
        }, {
            "0000000",
            "0011010",
            "0101100",
            "0001010",
            "0100100",
            "0011110",
            "0000000",
        },
    };
    // In cells: what must fit across and down the screen, the tags' spacing, and the height of the light part.
    static final int SIDE = 7, ACROSS = 9, DOWN = 20, APART = 9, LIGHT = 18;
    // Full white spreads into the black parts when the camera sees the screen at a slant.
    private static final int SOFT_WHITE = 0xFFB8B8B8;
    private final Paint paint = new Paint();

    Board(Context context) {
        super(context);
    }

    /** Side of one cell in pixels. Whole, so that no edge is blurred. */
    static int cell(int width, int height) {
        return Math.min(width / ACROSS, height / DOWN);
    }

    @Override
    protected void onDraw(Canvas canvas) {
        int cell = cell(getWidth(), getHeight());
        float middle = getHeight() / 2f, left = getWidth() / 2f - SIDE / 2f * cell;
        paint.setColor(SOFT_WHITE);
        canvas.drawRect(0, middle - LIGHT / 2f * cell, getWidth(), middle + LIGHT / 2f * cell, paint);
        paint.setColor(Color.BLACK);
        for (int tag = 0; tag < TAGS.length; tag++) {
            float top = middle + ((tag - 0.5f) * APART - SIDE / 2f) * cell;
            for (int row = 0; row < SIDE; row++) {
                for (int column = 0; column < SIDE; column++) {
                    if (TAGS[tag][row].charAt(column) == '0') {
                        canvas.drawRect(left + column * cell, top + row * cell,
                                left + (column + 1) * cell, top + (row + 1) * cell, paint);
                    }
                }
            }
        }
    }
}
