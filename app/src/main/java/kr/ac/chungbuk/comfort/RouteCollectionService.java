package kr.ac.chungbuk.comfort;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothManager;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * BLE 센서 수집 서비스. sensor 01~34 중 BLE 이름으로 식별되는 모든 센서를 수집합니다.
 * - 자동 모드: 앱을 켜면 시작. 같은 센서는 설정한 간격마다 한 번 저장합니다.
 * - 경로 모드: "이 경로 안내 시작"으로 시작. 지나가는 센서를 한 번씩 저장하고 도착/시간 초과 시 끝납니다.
 *   경로가 끝나면 자동 수집 설정이 켜져 있는 한 자동 모드로 돌아갑니다.
 */
public final class RouteCollectionService extends Service {
    static final String STATUS = "kr.ac.chungbuk.comfort.COLLECTION_STATUS";
    static final String STOP = "kr.ac.chungbuk.comfort.STOP_COLLECTION";
    static final String AMBIENT = "kr.ac.chungbuk.comfort.AMBIENT_COLLECTION";
    /** 길 안내 종료: 경로 수집만 끝내고, 자동 수집이 켜져 있으면 자동 수집으로 돌아갑니다. */
    static final String END_ROUTE = "kr.ac.chungbuk.comfort.END_ROUTE";
    static final String EXTRA_RESTART = "restart";
    static volatile boolean running;
    static volatile boolean ambient;
    static volatile String message = "";
    static volatile int savedCount;
    static volatile long startedAt;
    private static final String CHANNEL = "route_collection";
    private static final int NOTIFICATION_ID = 1713;
    private static final long PASS_WINDOW = 5000;
    private static final long QUIET_WINDOW = 2000;
    private static final long NEARBY_WINDOW = 120_000;
    private static final int NEARBY_LIMIT = 30;
    private static final Map<String, Seen> NEARBY = new ConcurrentHashMap<>();

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Set<String> targets = new HashSet<>();
    private final Set<String> recorded = new HashSet<>();
    private final Map<String, Long> lastSaved = new HashMap<>();
    private final Map<String, Pass> pending = new HashMap<>();
    private CollectionSettings settings;
    private BluetoothLeScanner scanner;
    private PowerManager.WakeLock wakeLock;
    private String arrival;
    private long deadline;

    private final ScanCallback callback = new ScanCallback() {
        @Override public void onScanResult(int callbackType, ScanResult result) {
            if (running) observe(result);
        }

        @Override public void onScanFailed(int errorCode) {
            if (running) finish("BLE 검색을 시작할 수 없습니다 (" + errorCode + ").");
        }
    };

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        // startForegroundService()로 시작됐으므로 어떤 경로로 끝나더라도 먼저 포그라운드로 전환합니다.
        if (!enterForeground(running ? message : "센서 수집을 준비하는 중입니다.")) return START_NOT_STICKY;
        if (intent == null || STOP.equals(intent.getAction())) {
            finish("센서 수집을 중단했습니다.");
            return START_NOT_STICKY;
        }
        if (END_ROUTE.equals(intent.getAction())) {
            if (running && !ambient) complete("길 안내를 마쳤습니다.");
            else if (running) publish(true, message);
            else finish(message);
            return START_NOT_STICKY;
        }
        if (AMBIENT.equals(intent.getAction())) {
            boolean restart = intent.getBooleanExtra(EXTRA_RESTART, false);
            if (running && !ambient) {
                publish(true, message);   // 경로 안내 중에는 방해하지 않습니다.
            } else if (running && !restart) {
                publish(true, message);
            } else {
                startAmbient(null);
            }
            return START_NOT_STICKY;
        }
        startRoute(intent);
        return START_NOT_STICKY;
    }

    private void startRoute(Intent intent) {
        reset();
        ambient = false;
        ArrayList<String> sensors = intent.getStringArrayListExtra("sensors");
        if (sensors != null) {
            for (String sensor : sensors) if (SensorAdvertisement.supports(sensor)) targets.add(sensor);
        }
        arrival = intent.getStringExtra("arrival");
        long duration = Math.max(1500L, intent.getIntExtra("seconds", 0) * 1500L);
        deadline = SystemClock.elapsedRealtime() + duration;
        begin(SensorAdvertisement.settings(CollectionSettings.SCAN_LOW_LATENCY), duration + PASS_WINDOW);
    }

    private void startAmbient(String reason) {
        reset();
        ambient = true;
        arrival = null;
        deadline = Long.MAX_VALUE;
        if (begin(SensorAdvertisement.settings(settings.scanMode), 0) && reason != null) {
            publish(true, reason + " " + progress());
        }
    }

    private boolean begin(ScanSettings scanSettings, long wakeMillis) {
        try {
            BluetoothManager manager = getSystemService(BluetoothManager.class);
            scanner = manager.getAdapter() == null ? null : manager.getAdapter().getBluetoothLeScanner();
            if (scanner == null) {
                finish("블루투스를 켜고 다시 시작해 주세요.");
                return false;
            }
            if (wakeMillis > 0) {
                wakeLock = getSystemService(PowerManager.class)
                        .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "CampusComfort:RouteCollection");
                wakeLock.acquire(wakeMillis);
            }
            startedAt = System.currentTimeMillis();
            publish(true, progress());
            scanner.startScan(Collections.singletonList(SensorAdvertisement.FILTER), scanSettings, callback);
            handler.postDelayed(tick, 500);
            return true;
        } catch (RuntimeException error) {
            finish("블루투스 및 위치 권한을 확인해 주세요.");
            return false;
        }
    }

    private void reset() {
        for (String sensor : new ArrayList<>(pending.keySet())) save(sensor);
        releaseScan();
        settings = CollectionSettings.load(this);
        targets.clear();
        recorded.clear();
        lastSaved.clear();
        pending.clear();
        savedCount = 0;
    }

    private void observe(ScanResult result) {
        try {
            String name = SensorAdvertisement.deviceName(result);
            String sensor = SensorAdvertisement.sensorName(name, settings.aliasesView());
            int rssi = result.getRssi();
            SensorAdvertisement.Measurement data = SensorAdvertisement.measurement(result);
            remember(name, result.getDevice().getAddress(), sensor, rssi, data, SensorAdvertisement.rawHex(result));
            if (sensor == null) return;
            long now = SystemClock.elapsedRealtime();
            if (ambient) {
                Long last = lastSaved.get(sensor);
                if (last != null && now - last < settings.cooldownMillis()) return;
            } else if (recorded.contains(sensor)) {
                return;
            }
            if (rssi < settings.rssiThreshold || data == null) return;
            Pass pass = pending.get(sensor);
            if (pass == null) {
                pass = new Pass(now);
                pending.put(sensor, pass);
            }
            pass.last = now;
            if (pass.data == null || rssi > pass.rssi) {
                pass.rssi = rssi;
                pass.data = data;
                pass.receivedAt = System.currentTimeMillis() / 1000;
                pass.mac = result.getDevice().getAddress();
            }
        } catch (SecurityException error) {
            finish("블루투스 권한이 해제되어 수집을 중단했습니다.");
        }
    }

    private void remember(String name, String mac, String sensor, int rssi, SensorAdvertisement.Measurement data, String raw) {
        String key = name == null ? mac : name.toLowerCase(Locale.ROOT);
        Seen seen = new Seen(name, mac, sensor, rssi, System.currentTimeMillis(),
                data == null ? null : data.temperature, data == null ? null : data.co2, raw);
        NEARBY.put(key, seen);
        if (NEARBY.size() > NEARBY_LIMIT) {
            String oldest = null;
            long time = Long.MAX_VALUE;
            for (Map.Entry<String, Seen> entry : NEARBY.entrySet()) {
                if (entry.getValue().time < time) {
                    time = entry.getValue().time;
                    oldest = entry.getKey();
                }
            }
            if (oldest != null) NEARBY.remove(oldest);
        }
    }

    /** 최근 2분 동안 감지된 센서 신호. 설정 화면의 "주변 센서 신호"에 표시합니다. */
    static JSONArray nearby() throws JSONException {
        long now = System.currentTimeMillis();
        List<Seen> list = new ArrayList<>();
        for (Seen seen : NEARBY.values()) if (now - seen.time <= NEARBY_WINDOW) list.add(seen);
        list.sort((a, b) -> Long.compare(b.time, a.time));
        JSONArray array = new JSONArray();
        for (Seen seen : list) {
            array.put(new JSONObject().put("name", seen.name == null ? JSONObject.NULL : seen.name)
                    .put("mac", seen.mac).put("sensor", seen.sensor == null ? JSONObject.NULL : seen.sensor)
                    .put("rssi", seen.rssi).put("time", seen.time)
                    .put("temp", seen.temp == null ? JSONObject.NULL : seen.temp)
                    .put("co2", seen.co2 == null ? JSONObject.NULL : seen.co2)
                    .put("raw", seen.raw == null ? JSONObject.NULL : seen.raw));
        }
        return array;
    }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            long now = SystemClock.elapsedRealtime();
            for (String sensor : new ArrayList<>(pending.keySet())) {
                Pass pass = pending.get(sensor);
                if (now - pass.first >= PASS_WINDOW || now - pass.last >= QUIET_WINDOW) {
                    save(sensor);
                    if (!ambient && sensor.equals(arrival)) {
                        complete("도착 센서를 감지해 경로 수집을 마쳤습니다.");
                        return;
                    }
                }
            }
            if (now >= deadline) {
                complete("예상 안내 시간이 지나 경로 수집을 마쳤습니다.");
            } else {
                handler.postDelayed(this, 500);
            }
        }
    };

    private void save(String sensor) {
        Pass pass = pending.remove(sensor);
        if (pass == null || pass.data == null) return;
        if (ambient) lastSaved.put(sensor, SystemClock.elapsedRealtime());
        else recorded.add(sensor);
        savedCount++;
        SensorUploadQueue.get(this).enqueue(sensor, pass.mac, pass.data, pass.receivedAt, pass.rssi);
        publish(true, progress());
    }

    private String progress() {
        if (ambient) return "자동 수집 중 · 저장 " + savedCount + "건";
        if (targets.isEmpty()) return "경로 수집 중 · 저장 " + savedCount + "건";
        int onRoute = 0;
        for (String sensor : recorded) if (targets.contains(sensor)) onRoute++;
        return "경로 수집 중 · 경로 센서 " + onRoute + " / " + targets.size() + " · 저장 " + savedCount + "건";
    }

    /** 경로 안내가 끝났을 때: 자동 수집이 켜져 있으면 자동 모드로 돌아가고, 아니면 종료합니다. */
    private void complete(String reason) {
        if (CollectionSettings.load(this).autoCollect) startAmbient(reason);
        else finish(reason);
    }

    private void finish(String reason) {
        for (String sensor : new ArrayList<>(pending.keySet())) save(sensor);
        releaseScan();
        ambient = false;
        publish(false, reason);
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    private void publish(boolean collecting, String text) {
        running = collecting;
        message = text;
        sendBroadcast(new Intent(STATUS).setPackage(getPackageName()));
        if (collecting) getSystemService(NotificationManager.class).notify(NOTIFICATION_ID, notification(text));
    }

    private boolean enterForeground(String text) {
        try {
            int type = Build.VERSION.SDK_INT >= 31 ? ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
                    : ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION;
            startForeground(NOTIFICATION_ID, notification(text), type);
            return true;
        } catch (RuntimeException error) {
            releaseScan();
            ambient = false;
            running = false;
            message = "블루투스 및 위치 권한을 확인해 주세요.";
            sendBroadcast(new Intent(STATUS).setPackage(getPackageName()));
            stopSelf();
            return false;
        }
    }

    private Notification notification(String text) {
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "센서 수집", NotificationManager.IMPORTANCE_LOW));
        int flags = PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT;
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), flags);
        PendingIntent stop = PendingIntent.getService(this, 1,
                new Intent(this, RouteCollectionService.class).setAction(STOP), flags);
        return new Notification.Builder(this, CHANNEL).setSmallIcon(android.R.drawable.ic_menu_mylocation)
                .setContentTitle("캠퍼스 쾌적 경로").setContentText(text).setContentIntent(open).setOngoing(true)
                .addAction(new Notification.Action.Builder(null, "수집 중단", stop).build()).build();
    }

    private void releaseScan() {
        handler.removeCallbacksAndMessages(null);
        if (scanner != null) {
            try { scanner.stopScan(callback); } catch (RuntimeException ignored) { }
            scanner = null;
        }
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        wakeLock = null;
    }

    @Override public void onDestroy() {
        releaseScan();
        ambient = false;
        if (running) {
            running = false;
            message = "센서 수집을 종료했습니다.";
            sendBroadcast(new Intent(STATUS).setPackage(getPackageName()));
        }
        super.onDestroy();
    }

    private static final class Pass {
        final long first;
        long last;
        long receivedAt;
        int rssi;
        String mac;
        SensorAdvertisement.Measurement data;

        Pass(long first) {
            this.first = first;
        }
    }

    private static final class Seen {
        final String name;
        final String mac;
        final String sensor;
        final int rssi;
        final long time;
        final Double temp;
        final Integer co2;
        final String raw;

        Seen(String name, String mac, String sensor, int rssi, long time, Double temp, Integer co2, String raw) {
            this.name = name;
            this.mac = mac;
            this.sensor = sensor;
            this.rssi = rssi;
            this.time = time;
            this.temp = temp;
            this.co2 = co2;
            this.raw = raw;
        }
    }
}
