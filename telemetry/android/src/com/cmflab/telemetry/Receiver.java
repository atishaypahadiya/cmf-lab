package com.cmflab.telemetry;

import android.content.Context;
import android.location.GnssStatus;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.SystemClock;
import android.telephony.CellIdentityLte;
import android.telephony.CellIdentityNr;
import android.telephony.CellInfo;
import android.telephony.CellInfoLte;
import android.telephony.CellInfoNr;
import android.telephony.CellSignalStrengthLte;
import android.telephony.CellSignalStrengthNr;
import android.telephony.TelephonyManager;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.List;
import java.util.concurrent.Executor;

/** Satellites, Wi-Fi and mobile signal as one JSON packet. The radios are on only between acquire and release. */
final class Receiver {
    private static final long FRESH_MS = 5_000;
    private static final long FUSED_FRESH_MS = 30_000;
    private static final int CELL_EVERY_MS = 2_000;

    private final LocationManager locations;
    private final WifiManager wifi;
    private final TelephonyManager phone;
    private final Executor executor;

    private int users;
    private Location gps, fused;
    private GnssStatus status;
    private long statusAt, cellsAsked;
    private List<CellInfo> cells = List.of();

    private final LocationListener onGps = location -> keep(location, true);
    private final LocationListener onFused = location -> keep(location, false);
    private final GnssStatus.Callback onStatus = new GnssStatus.Callback() {
        @Override
        public void onSatelliteStatusChanged(GnssStatus latest) {
            synchronized (Receiver.this) {
                status = latest;
                statusAt = SystemClock.elapsedRealtime();
            }
        }
    };

    Receiver(Context context) {
        locations = context.getSystemService(LocationManager.class);
        wifi = context.getSystemService(WifiManager.class);
        phone = context.getSystemService(TelephonyManager.class);
        executor = context.getMainExecutor();
    }

    synchronized void acquire() {
        if (users++ > 0) {
            return;
        }
        for (String provider : List.of(LocationManager.GPS_PROVIDER, LocationManager.FUSED_PROVIDER)) {
            if (locations.getAllProviders().contains(provider)) {
                locations.requestLocationUpdates(provider, 1000, 0, executor,
                        provider.equals(LocationManager.GPS_PROVIDER) ? onGps : onFused);
            }
        }
        locations.registerGnssStatusCallback(executor, onStatus);
    }

    synchronized void release() {
        if (--users > 0) {
            return;
        }
        locations.removeUpdates(onGps);
        locations.removeUpdates(onFused);
        locations.unregisterGnssStatusCallback(onStatus);
        gps = fused = null;
        status = null;
    }

    private synchronized void keep(Location location, boolean satellite) {
        if (satellite) {
            gps = location;
        } else {
            fused = location;
        }
    }

    private static boolean fresh(Location location, long limit) {
        return location != null
                && SystemClock.elapsedRealtime() - location.getElapsedRealtimeNanos() / 1_000_000 < limit;
    }

    synchronized boolean hasSatelliteFix() {
        return fresh(gps, FRESH_MS);
    }

    synchronized boolean hasAnyFix() {
        return hasSatelliteFix() || fresh(fused, FUSED_FRESH_MS);
    }

    synchronized JSONObject packet() throws JSONException {
        Location best = hasSatelliteFix() ? gps : fresh(fused, FUSED_FRESH_MS) ? fused : null;
        return new JSONObject()
                .put("sent_ms", SystemClock.elapsedRealtimeNanos() / 1e6)
                .put("fix", best == null ? JSONObject.NULL : fix(best, best == gps))
                .put("satellites", satellites())
                .put("rf", new JSONObject().put("wifi", wifi()).put("cell", cell()));
    }

    private static Object known(boolean has, double value) {
        return has && Double.isFinite(value) ? (Object) value : JSONObject.NULL;
    }

    private static JSONObject fix(Location at, boolean satellite) throws JSONException {
        return new JSONObject()
                .put("lat", at.getLatitude())
                .put("lon", at.getLongitude())
                .put("altitude", known(at.hasAltitude(), at.getAltitude()))
                .put("speed", known(at.hasSpeed(), at.getSpeed()))
                .put("bearing", known(at.hasBearing(), at.getBearing()))
                .put("accuracy_m", known(at.hasAccuracy(), at.getAccuracy()))
                .put("utc_timestamp", at.getTime())
                .put("provider", satellite ? "gps" : "fused");
    }

    private static String constellation(int type) {
        return switch (type) {
            case GnssStatus.CONSTELLATION_GPS -> "GPS";
            case GnssStatus.CONSTELLATION_SBAS -> "SBAS";
            case GnssStatus.CONSTELLATION_GLONASS -> "GLONASS";
            case GnssStatus.CONSTELLATION_QZSS -> "QZSS";
            case GnssStatus.CONSTELLATION_BEIDOU -> "BeiDou";
            case GnssStatus.CONSTELLATION_GALILEO -> "Galileo";
            case GnssStatus.CONSTELLATION_IRNSS -> "NavIC";
            default -> "Unknown";
        };
    }

    private JSONArray satellites() throws JSONException {
        JSONArray all = new JSONArray();
        if (status == null || SystemClock.elapsedRealtime() - statusAt > FRESH_MS) {
            return all;
        }
        for (int i = 0; i < status.getSatelliteCount(); i++) {
            all.put(new JSONObject()
                    .put("constellation", constellation(status.getConstellationType(i)))
                    .put("svid", status.getSvid(i))
                    .put("azimuth_deg", known(true, status.getAzimuthDegrees(i)))
                    .put("elevation_deg", known(true, status.getElevationDegrees(i)))
                    .put("cn0_dbhz", known(true, status.getCn0DbHz(i)))
                    .put("carrier_freq_hz", status.hasCarrierFrequencyHz(i)
                            ? known(true, status.getCarrierFrequencyHz(i)) : JSONObject.NULL)
                    .put("used_in_fix", status.usedInFix(i)));
        }
        return all;
    }

    // The replacement reports only changes, and only to a callback; a 1 Hz packet wants the current value.
    @SuppressWarnings("deprecation")
    private JSONObject wifi() throws JSONException {
        WifiInfo info = wifi.getConnectionInfo();
        String standard = switch (info.getWifiStandard()) {
            case 4 -> "Wi-Fi 4";
            case 5 -> "Wi-Fi 5";
            case 6 -> "Wi-Fi 6";
            case 8 -> "Wi-Fi 7";
            default -> null;
        };
        return new JSONObject()
                .put("rssi_dbm", info.getRssi())
                .put("link_mbps", info.getLinkSpeed())
                .put("freq_mhz", info.getFrequency())
                .put("bssid", info.getBSSID() == null ? JSONObject.NULL : info.getBSSID())
                .put("standard", standard == null ? JSONObject.NULL : standard);
    }

    private Object cell() throws JSONException {
        long now = SystemClock.elapsedRealtime();
        if (now - cellsAsked > CELL_EVERY_MS) {
            cellsAsked = now;
            phone.requestCellInfoUpdate(executor, new TelephonyManager.CellInfoCallback() {
                @Override
                public void onCellInfo(List<CellInfo> latest) {
                    synchronized (Receiver.this) {
                        cells = latest;
                    }
                }

                @Override
                public void onError(int code, Throwable detail) {
                    Log.w(TelemetryService.TAG, "no mobile signal details, code " + code, detail);
                }
            });
        }
        for (CellInfo cell : cells) {
            // With calls going over Wi-Fi, the serving cell is sometimes listed as not registered.
            if (!cell.isRegistered() && cell.getCellConnectionStatus() != CellInfo.CONNECTION_PRIMARY_SERVING) {
                continue;
            }
            if (cell instanceof CellInfoNr nr) {
                CellSignalStrengthNr signal = (CellSignalStrengthNr) nr.getCellSignalStrength();
                CellIdentityNr id = (CellIdentityNr) nr.getCellIdentity();
                return cell("5G NR", signal.getSsRsrp(), signal.getSsRsrq(), signal.getSsSinr(), "n", id.getBands(),
                        id.getPci());
            }
            if (cell instanceof CellInfoLte lte) {
                CellSignalStrengthLte signal = lte.getCellSignalStrength();
                CellIdentityLte id = lte.getCellIdentity();
                return cell("LTE", signal.getRsrp(), signal.getRsrq(), signal.getRssnr(), "B", id.getBands(), id.getPci());
            }
        }
        return JSONObject.NULL;
    }

    private static JSONObject cell(String type, int rsrp, int rsrq, int sinr, String prefix, int[] bands, int pci)
            throws JSONException {
        return new JSONObject()
                .put("type", type)
                .put("rsrp_dbm", rsrp)
                .put("rsrq_db", rsrq)
                .put("sinr_db", sinr)
                .put("band", bands.length > 0 ? prefix + bands[0] : JSONObject.NULL)
                .put("pci", pci);
    }
}
