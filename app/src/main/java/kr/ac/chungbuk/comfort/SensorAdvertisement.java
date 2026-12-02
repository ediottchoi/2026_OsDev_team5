package kr.ac.chungbuk.comfort;

import android.bluetooth.le.ScanFilter;
import android.bluetooth.le.ScanRecord;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.os.ParcelUuid;
import android.util.Log;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 캠퍼스 가로등 센서의 BLE 광고를 해석합니다. sensor 01~34 전체를 대상으로 합니다. */
final class SensorAdvertisement {
    private static final ParcelUuid SERVICE = ParcelUuid.fromString("0000181a-0000-1000-8000-00805f9b34fb");
    private static final Pattern SENSOR_NAME = Pattern.compile("(?i)^\\s*sensor[\\s_-]*0*(\\d{1,2})\\s*$");
    static final int FIRST_SENSOR = 1;
    static final int LAST_SENSOR = 34;

    /** 실습 로그로 확인된 기본 BLE 이름 → 센서 ID. 설정 화면에서 이름을 추가하면 이 표보다 우선합니다. */
    static final Map<String, String> BUILT_IN_ALIASES;
    static {
        Map<String, String> aliases = new LinkedHashMap<>();
        aliases.put("opensrc1", "sensor 07");
        aliases.put("opensrc2", "sensor 15");
        aliases.put("opensrc3", "sensor 31");
        aliases.put("opensrc4", "sensor 32");
        aliases.put("opensrc5", "sensor 33");
        BUILT_IN_ALIASES = Collections.unmodifiableMap(aliases);
    }

    static final ScanFilter FILTER = new ScanFilter.Builder().setServiceData(SERVICE, new byte[0]).build();

    static ScanSettings settings(String mode) {
        int scanMode;
        switch (mode) {
            case CollectionSettings.SCAN_LOW_POWER: scanMode = ScanSettings.SCAN_MODE_LOW_POWER; break;
            case CollectionSettings.SCAN_LOW_LATENCY: scanMode = ScanSettings.SCAN_MODE_LOW_LATENCY; break;
            default: scanMode = ScanSettings.SCAN_MODE_BALANCED;
        }
        return new ScanSettings.Builder().setScanMode(scanMode).build();
    }

    /** "sensor 7", "Sensor_07", "sensor07" 등을 "sensor 07"로 정규화합니다. 범위 밖이면 null. */
    static String normalize(String raw) {
        if (raw == null) return null;
        Matcher match = SENSOR_NAME.matcher(raw);
        if (!match.matches()) return null;
        int number = Integer.parseInt(match.group(1));
        if (number < FIRST_SENSOR || number > LAST_SENSOR) return null;
        return String.format(Locale.ROOT, "sensor %02d", number);
    }

    static boolean supports(String sensor) {
        return sensor != null && sensor.equals(normalize(sensor));
    }

    static String deviceName(ScanResult result) {
        ScanRecord record = result.getScanRecord();
        String name = record == null ? null : record.getDeviceName();
        if (name == null) name = result.getDevice().getName();
        return name == null ? null : name.trim();
    }

    /** BLE 이름을 센서 ID로 바꿉니다. 사용자 매핑 → 기본 매핑 → "sensor NN" 형식 순서로 확인합니다. */
    static String sensorName(String name, Map<String, String> customAliases) {
        if (name == null) return null;
        String key = name.trim().toLowerCase(Locale.ROOT);
        String custom = customAliases == null ? null : customAliases.get(key);
        if (custom != null) return custom;
        String builtIn = BUILT_IN_ALIASES.get(key);
        if (builtIn != null) return builtIn;
        return normalize(name);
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
