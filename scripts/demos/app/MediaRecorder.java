package com.cmflab.voicetracer;

import android.content.Context;
import android.os.SystemClock;

import java.io.BufferedReader;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;

/** Stands in for the microphone in demo builds: hands over a synthetic voice and how loud it was, and hears nothing. */
final class MediaRecorder {
    static final class AudioSource {
        static final int MIC = 1;
    }

    static final class OutputFormat {
        static final int MPEG_4 = 2;
    }

    static final class AudioEncoder {
        static final int AAC = 3;
    }

    interface Listener {
        void onError(MediaRecorder recorder, int what, int extra);
    }

    private static final int STEP_MS = 40;
    private final Context context;
    private int[] levels;
    private File file;
    private long startedAt;

    MediaRecorder(Context context) {
        this.context = context;
    }

    MediaRecorder() {
        throw new IllegalStateException("Film demos on Android 12 or newer");
    }

    void setAudioSource(int source) { }
    void setOutputFormat(int format) { }
    void setAudioEncoder(int encoder) { }
    void setAudioChannels(int channels) { }
    void setAudioSamplingRate(int rate) { }
    void setAudioEncodingBitRate(int rate) { }
    void setOnErrorListener(Listener listener) { }
    void pause() { }
    void resume() { }
    void release() { }

    void setOutputFile(File file) {
        this.file = file;
    }

    void prepare() throws IOException {
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(
                context.getResources().openRawResource(R.raw.levels)))) {
            levels = reader.lines().mapToInt(Integer::parseInt).toArray();
        }
        Files.createFile(file.toPath());
    }

    void start() {
        startedAt = SystemClock.uptimeMillis();
    }

    int getMaxAmplitude() {
        int step = (int) ((SystemClock.uptimeMillis() - startedAt) / STEP_MS);
        return step < levels.length ? levels[step] : 0;
    }

    void stop() {
        try (InputStream voice = context.getResources().openRawResource(R.raw.voice)) {
            Files.copy(voice, file.toPath(), StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException error) {
            throw new IllegalStateException(error);
        }
    }
}
