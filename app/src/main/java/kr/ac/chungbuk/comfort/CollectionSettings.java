package kr.ac.chungbuk.comfort;

import android.content.Context;
import android.content.SharedPreferences;
import java.util.Collections;
import java.util.Iterator;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import org.json.JSONException;
import org.json.JSONObject;

/** 설정 화면에서 바꾸는 수집·전송 설정. 값은 SharedPreferences에 저장합니다. */
final class CollectionSettings {
    static final String SCAN_LOW_POWER = "low_power";
    static final String SCAN_BALANCED = "balanced";
    static final String SCAN_LOW_LATENCY = "low_latency";
    static final int MIN_RSSI = -95;
    static final int MAX_RSSI = -50;
    private static final String PREFS = "collection";

    boolean autoCollect = true;
    String scanMode = SCAN_BALANCED;
    int rssiThreshold = -75;
    int cooldownMinutes = 10;
    boolean upload = true;
    /** 사용자 매핑: 소문자 BLE 이름 → "sensor NN" */
    Map<String, String> aliases = new TreeMap<>();

    static CollectionSettings load(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        CollectionSettings settings = new CollectionSettings();
        settings.autoCollect = prefs.getBoolean("auto", true);
        settings.scanMode = scanMode(prefs.getString("scan_mode", SCAN_BALANCED));
        settings.rssiThreshold = clamp(prefs.getInt("rssi", -75), MIN_RSSI, MAX_RSSI);
        settings.cooldownMinutes = clamp(prefs.getInt("cooldown", 10), 1, 120);
        settings.upload = prefs.getBoolean("upload", true);
        try {
            settings.aliases = aliases(new JSONObject(prefs.getString("aliases", "{}")));
        } catch (JSONException ignored) { }
        return settings;
    }

    void save(Context context) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                .putBoolean("auto", autoCollect).putString("scan_mode", scanMode)
                .putInt("rssi", rssiThreshold).putInt("cooldown", cooldownMinutes)
                .putBoolean("upload", upload).putString("aliases", new JSONObject(aliases).toString())
                .apply();
    }

    /** 화면에서 보낸 JSON을 검증해 반영합니다. 빠진 항목은 기존 값을 유지합니다. */
    static CollectionSettings fromJson(Context context, JSONObject json) throws JSONException {
        CollectionSettings settings = load(context);
        if (json.has("autoCollect")) settings.autoCollect = json.getBoolean("autoCollect");
        if (json.has("scanMode")) settings.scanMode = scanMode(json.getString("scanMode"));
        if (json.has("rssiThreshold")) settings.rssiThreshold = clamp(json.getInt("rssiThreshold"), MIN_RSSI, MAX_RSSI);
        if (json.has("cooldownMinutes")) settings.cooldownMinutes = clamp(json.getInt("cooldownMinutes"), 1, 120);
        if (json.has("upload")) settings.upload = json.getBoolean("upload");
        if (json.has("aliases")) settings.aliases = aliases(json.getJSONObject("aliases"));
        return settings;
    }

    JSONObject toJson() throws JSONException {
        return new JSONObject().put("autoCollect", autoCollect).put("scanMode", scanMode)
                .put("rssiThreshold", rssiThreshold).put("cooldownMinutes", cooldownMinutes)
                .put("upload", upload).put("aliases", new JSONObject(aliases))
                .put("builtInAliases", new JSONObject(SensorAdvertisement.BUILT_IN_ALIASES))
                .put("rssiRange", new org.json.JSONArray().put(MIN_RSSI).put(MAX_RSSI));
    }

    Map<String, String> aliasesView() {
        return Collections.unmodifiableMap(aliases);
    }

    long cooldownMillis() {
        return cooldownMinutes * 60_000L;
    }

    private static Map<String, String> aliases(JSONObject json) throws JSONException {
        Map<String, String> result = new TreeMap<>();
        Iterator<String> keys = json.keys();
        while (keys.hasNext()) {
            String name = keys.next();
            String key = name.trim().toLowerCase(Locale.ROOT);
            String sensor = SensorAdvertisement.normalize(json.getString(name));
            if (!key.isEmpty() && key.length() <= 40 && sensor != null) result.put(key, sensor);
        }
        return result;
    }

    private static String scanMode(String value) {
        return SCAN_LOW_POWER.equals(value) || SCAN_LOW_LATENCY.equals(value) ? value : SCAN_BALANCED;
    }

    private static int clamp(int value, int min, int max) {
        return Math.max(min, Math.min(max, value));
    }
}
