package com.cmflab.telemetry;

/** When to switch wireless debugging back on. Android switches it off whenever Wi-Fi drops or roams. */
public final class Reconnect {
    public interface Phone {
        boolean wanted();

        boolean onWifi();

        boolean debugging();

        int refusals();

        /** Also remembers the current network, for sameNetwork(). */
        void setRefusals(int count);

        boolean sameNetwork();

        void enable();

        /** Wait long enough for Android to refuse. */
        void settle();

        /** Call connected() the next time Wi-Fi arrives. Android honours this once, so ask after every drop. */
        void awaitWifi();

        void recheckLater();
    }

    // Roaming at the wrong moment looks like a refusal, so one is not proof.
    private static final int ATTEMPTS = 2;

    private final Phone phone;

    public Reconnect(Phone phone) {
        this.phone = phone;
    }

    public void connected() {
        phone.setRefusals(0);
        attempt();
    }

    /** Debugging was switched on or off, by Android or by hand. */
    public void changed() {
        if (phone.debugging()) {
            phone.setRefusals(0);
        } else if (phone.refusals() == 0) {
            attempt();
        }
    }

    /** Some minutes after a refusal. Leaving the network that refused changes nothing that would wake the app. */
    public void recheck() {
        if (!phone.wanted() || phone.debugging()) {
            return;
        }
        if (!phone.onWifi() || !phone.sameNetwork()) {
            connected();
        } else if (phone.refusals() < ATTEMPTS) {
            attempt();
        } else {
            phone.recheckLater();
        }
    }

    private void attempt() {
        if (!phone.wanted()) {
            return;
        }
        if (!phone.onWifi()) {
            phone.awaitWifi();
            return;
        }
        if (phone.debugging()) {
            return;
        }
        phone.enable();
        phone.settle();
        if (phone.debugging()) {
            return;
        }
        if (!phone.onWifi()) {
            phone.awaitWifi();
            return;
        }
        // On an untrusted network Android switches it straight back off and shows a prompt.
        // Trying again right away would bring the prompt back every few seconds.
        phone.setRefusals(phone.refusals() + 1);
        phone.recheckLater();
    }
}
