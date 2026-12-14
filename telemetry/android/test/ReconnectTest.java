import com.cmflab.telemetry.Reconnect;

/** A phone on paper: Android may refuse on an untrusted network by switching debugging straight back off. */
class ReconnectTest {
    static class Phone implements Reconnect.Phone {
        boolean wanted = true, wifi = true, debugging, trusted = true, waiting, rechecking;
        int network = 1, refusedOn, refusals, enabled;

        public boolean wanted() { return wanted; }
        public boolean onWifi() { return wifi; }
        public boolean debugging() { return debugging; }
        public int refusals() { return refusals; }
        public void setRefusals(int count) { refusals = count; refusedOn = network; }
        public boolean sameNetwork() { return network == refusedOn; }
        public void enable() { enabled++; debugging = trusted; }
        public void settle() { }
        public void awaitWifi() { waiting = true; }
        public void recheckLater() { rechecking = true; }

        /** Android's wake-up comes once for each time it is asked for. */
        void wifiArrives() {
            wifi = true;
            network++;
            if (waiting) {
                waiting = false;
                new Reconnect(this).connected();
            }
        }

        void wifiDrops() {
            wifi = false;
            boolean was = debugging;
            debugging = false;
            if (was) new Reconnect(this).changed();
        }

        void roams() {
            debugging = false;
            new Reconnect(this).changed();
        }

        void tenMinutesPass() {
            if (rechecking) {
                rechecking = false;
                new Reconnect(this).recheck();
            }
        }
    }

    static void check(boolean ok, String what) {
        if (!ok) throw new AssertionError(what);
    }

    static void expect(String what, Phone phone, int enabled, boolean debugging) {
        check(phone.enabled == enabled, what + ": enabled " + phone.enabled + " times, expected " + enabled);
        check(phone.debugging == debugging, what + ": debugging is " + phone.debugging);
    }

    public static void main(String[] args) {
        Phone phone = new Phone();
        new Reconnect(phone).connected();
        expect("turns debugging on when Wi-Fi connects", phone, 1, true);
        new Reconnect(phone).connected();
        expect("leaves it alone when already on", phone, 1, true);
        for (int night = 2; night <= 5; night++) {
            phone.wifiDrops();
            expect("waits while Wi-Fi is away", phone, night - 1, false);
            phone.wifiArrives();
            expect("comes back after every drop, not only the first", phone, night, true);
        }
        phone.roams();
        expect("comes back after roaming between access points", phone, 6, true);

        phone = new Phone();
        phone.wanted = false;
        new Reconnect(phone).connected();
        new Reconnect(phone).changed();
        new Reconnect(phone).recheck();
        expect("does nothing with Auto-ADB off", phone, 0, false);
        check(!phone.waiting && !phone.rechecking, "asks for no wake-ups with Auto-ADB off");

        phone = new Phone();
        phone.trusted = false;
        new Reconnect(phone).connected();
        for (int i = 0; i < 5; i++) new Reconnect(phone).changed();
        expect("does not repeat the prompt on an untrusted network", phone, 1, false);
        for (int i = 0; i < 20; i++) phone.tenMinutesPass();
        expect("tries an untrusted network once more, then stops", phone, 2, false);
        phone.trusted = true;
        phone.wifiDrops();
        phone.network++;
        phone.wifi = true;
        phone.tenMinutesPass();
        expect("notices it has moved to another network", phone, 3, true);

        phone = new Phone();
        phone.trusted = false;
        new Reconnect(phone).connected();
        phone.wifiDrops();
        phone.tenMinutesPass();
        phone.trusted = true;
        phone.wifiArrives();
        expect("recovers at home after leaving an untrusted network", phone, 2, true);

        phone = new Phone();
        phone.trusted = false;
        new Reconnect(phone).connected();
        phone.debugging = phone.trusted = true;
        new Reconnect(phone).changed();
        phone.roams();
        expect("works normally once the prompt is accepted", phone, 2, true);

        Phone leaving = new Phone() {
            public void enable() { enabled++; wifi = false; }
        };
        new Reconnect(leaving).connected();
        check(leaving.refusals == 0 && leaving.waiting, "losing Wi-Fi meanwhile is not a refusal");
    }
}
