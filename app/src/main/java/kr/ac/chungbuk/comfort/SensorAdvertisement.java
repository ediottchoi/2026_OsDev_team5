package kr.ac.chungbuk.comfort;

import android.bluetooth.le.ScanFilter;
import android.bluetooth.le.ScanRecord;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.os.ParcelUuid;
import android.util.Log;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Locale;

final class SensorAdvertisement {
    private static final ParcelUuid SERVICE = ParcelUuid.fromString("0000181a-0000-1000-8000-00805f9b34fb");

    static final ScanFilter FILTER = new ScanFilter.Builder().setServiceData(SERVICE, new byte[0]).build();
    static final ScanSettings SETTINGS = new ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build();

    static boolean supports(String sensor) {
        return sensor != null && sensor.matches("sensor (07|15|31|32|33)");
    }

    static String sensorName(ScanResult result) {
        ScanRecord record = result.getScanRecord();
        String name = record == null ? null : record.getDeviceName();
        if (name == null) name = result.getDevice().getName();
        return sensorName(name);
    }

    static String sensorName(String name) {
        if (name == null) return null;
        switch (name.trim().toLowerCase(Locale.ROOT)) {
            case "opensrc1": return "sensor 07";
            case "opensrc2": return "sensor 15";
            case "opensrc3": return "sensor 31";
            case "opensrc4": return "sensor 32";
            case "opensrc5": return "sensor 33";
            default: return null;
        }
    }

    static Measurement measurement(ScanResult result) {
        ScanRecord record = result.getScanRecord();
        return record == null ? null : measurement(record.getServiceData(SERVICE));
    }

    static Measurement measurement(byte[] data) {
        if (data == null || data.length != 13) {
            if (data != null) Log.w("SensorAdvertisement", "Unsupported service data length: " + data.length);
            return null;
        }
        ByteBuffer bytes = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN);
        double temperature = bytes.getShort() / 100.0;
        int co2 = Short.toUnsignedInt(bytes.getShort(7));
        long measuredAt = Integer.toUnsignedLong(bytes.getInt(9));
        return new Measurement(temperature, co2, measuredAt);
    }

    static final class Measurement {
        final double temperature;
        final int co2;
        final long measuredAt;

        Measurement(double temperature, int co2, long measuredAt) {
            this.temperature = temperature;
            this.co2 = co2;
            this.measuredAt = measuredAt;
        }
    }
}
