package com.cmflab.telemetry;

import android.app.job.JobParameters;
import android.app.job.JobService;

/** Runs a few seconds after wireless debugging is switched on or off, and some minutes after a refusal. */
public final class AutoAdbJob extends JobService {
    @Override
    public boolean onStartJob(JobParameters parameters) {
        AutoAdb auto = new AutoAdb(this);
        int id = parameters.getJobId();
        new Thread(() -> {
            if (id == AutoAdb.RECHECK) {
                new Reconnect(auto).recheck();
            } else {
                // First, so that a change made while this runs is not missed.
                auto.keepWatching(id);
                new Reconnect(auto).changed();
            }
            jobFinished(parameters, false);
        }, "auto-adb").start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters parameters) {
        return true;
    }
}
