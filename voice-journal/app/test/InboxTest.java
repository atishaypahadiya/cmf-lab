import com.cmflab.voicetracer.Inbox;

import java.io.File;
import java.nio.file.Files;
import java.util.Arrays;

class InboxTest {
    private static void check(boolean right, String what) {
        if (!right) {
            throw new AssertionError(what);
        }
    }

    private static String names(File folder) {
        String[] names = folder.list();
        Arrays.sort(names);
        return String.join(" ", names);
    }

    public static void main(String[] args) throws Exception {
        File folder = Files.createTempDirectory("inbox").toFile();
        Inbox inbox = new Inbox(folder);
        String name = Inbox.name(1_797_200_405_000L);
        check(name.equals("20261213T222005Z"), "named by UTC time, got " + name);

        Files.writeString(inbox.recording(name).toPath(), "sound");
        check(names(folder).equals(name + ".m4a.tmp"), "recording is a .tmp: " + names(folder));
        check(inbox.queued() == 0, "a recording in progress is not queued");

        inbox.commit(name, "{\"lat\":1}");
        check(names(folder).equals(name + ".json " + name + ".m4a"), "both finished: " + names(folder));
        check(inbox.queued() == 1, "queued once finished");
        check(Files.readString(new File(folder, name + ".json").toPath()).equals("{\"lat\":1}"), "details kept");

        check(inbox.free(1_797_200_405_000L) == 1_797_200_406_000L, "a taken second moves on by one");
        check(inbox.free(1_797_200_500_000L) == 1_797_200_500_000L, "a free second is used as it is");

        boolean failed = false;
        try {
            inbox.commit("20261213T230000Z", "{}");
        } catch (java.io.IOException expected) {
            failed = true;
        }
        check(failed && inbox.queued() == 1, "no sound, no entry");
        check(names(folder).equals(name + ".json " + name + ".m4a"), "a failed commit leaves nothing: " + names(folder));

        Files.writeString(inbox.recording("20261213T230000Z").toPath(), "sound");
        check(inbox.unfinished().equals(java.util.List.of("20261213T230000Z")), "finds what a crash left");
        check(Inbox.millis("20261213T222005Z") == 1_797_200_405_000L, "reads its own names");
    }
}
