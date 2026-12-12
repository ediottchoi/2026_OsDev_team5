package kr.ac.chungbuk.comfort;

import android.bluetooth.le.ScanFilter;
import android.bluetooth.le.ScanRecord;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.os.ParcelUuid;
import android.util.Log;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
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

    /** 앱이 인식하는 전체 센서 ID: sensor 01 ~ sensor 34. 센서는 이 번호로만 식별합니다. */
    static final List<String> ALL_SENSORS;
    static {
        List<String> sensors = new ArrayList<>();
        for (int n = FIRST_SENSOR; n <= LAST_SENSOR; n++) sensors.add(String.format(Locale.ROOT, "sensor %02d", n));
        ALL_SENSORS = Collections.unmodifiableList(sensors);
    }

    /**
     * 하위 호환: 실습 로그에서 확인된 옛 BLE 광고 이름을 센서 번호로 바꿉니다.
     * 화면에는 노출하지 않으며, 해당 기기가 "sensor NN" 이름으로 바뀌면 지워도 됩니다.
     */
    private static final Map<String, String> LEGACY_NAMES;
    static {
        Map<String, String> names = new LinkedHashMap<>();
        names.put("opensrc1", "sensor 07");
        names.put("opensrc2", "sensor 15");
        names.put("opensrc3", "sensor 31");
        names.put("opensrc4", "sensor 32");
        names.put("opensrc5", "sensor 33");
        LEGACY_NAMES = Collections.unmodifiableMap(names);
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

    /** BLE 이름을 센서 ID로 바꿉니다. 사용자 매핑 → "sensor NN" 형식 → 옛 BLE 이름 순서로 확인합니다. */
    static String sensorName(String name, Map<String, String> customAliases) {
        if (name == null) return null;
        String key = name.trim().toLowerCase(Locale.ROOT);
        String custom = customAliases == null ? null : customAliases.get(key);
        if (custom != null) return custom;
        String numbered = normalize(name);
        if (numbered != null) return numbered;
        return LEGACY_NAMES.get(key);
    }

    /**
     * 연구실 센서 서비스 데이터 최소 길이. 명세(3번)는 8바이트(co2 + 기온 + timestamp)지만,
     * 2026-12-12 현장 확인 결과 실제 센서는 timestamp 없이 4바이트(co2 + 기온)만 보냅니다.
     * 예) sensor 06 "CE 02 09 05" → co2 718ppm, 12.89℃ (같은 시각 direct 값 752ppm, 12.45℃)
     */
    static final int LAB_LENGTH = 4;
    private static final int LAB_WITH_TIME = 8;
    /** 오픈소스 센서 서비스 데이터 최소 길이. 뒤에 검증용 바이트가 붙을 수 있어 앞 13바이트만 읽습니다. */
    static final int OPENSRC_LENGTH = 13;

    /** 진단용: 0x181A 서비스 데이터를 "길이B: 16진수"로 돌려줍니다. 없으면 null. */
    static String rawHex(ScanResult result) {
        ScanRecord record = result.getScanRecord();
        byte[] data = record == null ? null : record.getServiceData(SERVICE);
        if (data == null) return null;
        StringBuilder text = new StringBuilder().append(data.length).append("B:");
        for (byte b : data) text.append(' ').append(String.format(Locale.ROOT, "%02X", b & 0xFF));
        return text.toString();
    }

    static Measurement measurement(ScanResult result) {
        ScanRecord record = result.getScanRecord();
        return record == null ? null : measurement(deviceName(result), record.getServiceData(SERVICE));
    }

    /**
     * 서비스 데이터를 해석합니다. 두 센서 모두 UUID가 0x181A라 BLE 이름으로 형식을 고르고 길이도 확인합니다.
     * - 연구실 센서("sensor NN"): 4바이트 이상, co2(uint16) + 기온×100(int16) [+ timestamp(uint32)]
     * - 오픈소스 센서(opensrc1~5): 13바이트 이상, 온도×100(int16) + 습도 + AQI + TVOC + eCO2(uint16) + timestamp(uint32)
     * 이름으로 판단할 수 없는 기기(사용자 매핑)는 길이로 고릅니다. 이름과 길이가 맞지 않으면 버립니다.
     */
    static Measurement measurement(String name, byte[] data) {
        if (data == null) return null;
        String key = name == null ? "" : name.trim().toLowerCase(Locale.ROOT);
        boolean opensrc = LEGACY_NAMES.containsKey(key);
        boolean lab = normalize(name) != null;
        if (!opensrc && !lab) {
            opensrc = data.length >= OPENSRC_LENGTH;
            lab = !opensrc && data.length >= LAB_LENGTH;
        }
        ByteBuffer bytes = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN);
        Measurement result = null;
        if (opensrc && data.length >= OPENSRC_LENGTH) {
            double temperature = bytes.getShort(0) / 100.0;
            int co2 = Short.toUnsignedInt(bytes.getShort(7));
            long measuredAt = Integer.toUnsignedLong(bytes.getInt(9));
            result = new Measurement(temperature, co2, measuredAt);
        } else if (lab && data.length >= LAB_LENGTH) {
            // timestamp가 없으면 0으로 두고, 업로드 시 휴대폰 수신 시각을 씁니다(SensorUploadQueue).
            int co2 = Short.toUnsignedInt(bytes.getShort(0));
            double temperature = bytes.getShort(2) / 100.0;
            long measuredAt = data.length >= LAB_WITH_TIME ? Integer.toUnsignedLong(bytes.getInt(4)) : 0;
            result = new Measurement(temperature, co2, measuredAt);
        }
        if (result != null && plausible(result)) return result;
        Log.w("SensorAdvertisement", "Unsupported service data (" + data.length + " bytes) for " + name);
        return null;
    }

    /** 형식을 잘못 읽었을 때 엉뚱한 값이 서버로 올라가지 않도록 범위를 확인합니다. */
    private static boolean plausible(Measurement m) {
        return m.temperature >= -40 && m.temperature <= 60 && m.co2 <= 20000;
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
