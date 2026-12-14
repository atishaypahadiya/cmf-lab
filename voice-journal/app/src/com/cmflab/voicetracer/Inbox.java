package com.cmflab.voicetracer;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;

/** Recordings waiting for the Mac. A name ending in .m4a is always complete. */
public final class Inbox {
    private static final DateTimeFormatter NAME = DateTimeFormatter.ofPattern("yyyyMMdd'T'HHmmss'Z'");
    private static final String SOUND = ".m4a", DETAILS = ".json", PARTIAL = ".tmp";
    private final File folder;

    public Inbox(File folder) {
        this.folder = folder;
    }

    public static String name(long millis) {
        return NAME.format(Instant.ofEpochMilli(millis).atOffset(ZoneOffset.UTC));
    }

    public static long millis(String name) {
        return LocalDateTime.parse(name, NAME).toInstant(ZoneOffset.UTC).toEpochMilli();
    }

    /** The first moment from this one on whose name is not taken. */
    public long free(long millis) {
        while (file(name(millis), SOUND).exists() || recording(name(millis)).exists()) {
            millis += 1000;
        }
        return millis;
    }

    public File recording(String name) {
        return file(name, SOUND + PARTIAL);
    }

    private File file(String name, String ending) {
        return new File(folder, name + ending);
    }

    /** Make a recording visible to the Mac. The sound is renamed last, so its details are always there first. */
    public void commit(String name, String details) throws IOException {
        File sound = recording(name), partial = file(name, DETAILS + PARTIAL);
        if (!sound.exists()) {
            throw new IOException("no recording named " + name);
        }
        try (FileOutputStream out = new FileOutputStream(partial)) {
            out.write(details.getBytes(StandardCharsets.UTF_8));
            out.getFD().sync();
        }
        try (FileOutputStream out = new FileOutputStream(sound, true)) {
            out.getFD().sync();
        }
        Files.move(partial.toPath(), file(name, DETAILS).toPath(), StandardCopyOption.ATOMIC_MOVE);
        Files.move(sound.toPath(), file(name, SOUND).toPath(), StandardCopyOption.ATOMIC_MOVE);
    }

    public int queued() {
        return ending(SOUND).size();
    }

    /** Recordings that were never finished, because the app or the phone stopped. */
    public List<String> unfinished() {
        return ending(SOUND + PARTIAL);
    }

    private List<String> ending(String ending) {
        List<String> found = new ArrayList<>();
        String[] names = folder.list();
        for (String name : names == null ? new String[0] : names) {
            if (name.endsWith(ending)) {
                found.add(name.substring(0, name.length() - ending.length()));
            }
        }
        return found;
    }
}
