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
import java.util.Map;
import java.util.Set;

public final class RouteCollectionService extends Service {
    static final String STATUS = "kr.ac.chungbuk.comfort.COLLECTION_STATUS";
    static final String STOP = "kr.ac.chungbuk.comfort.STOP_COLLECTION";
    static volatile boolean running;
    static volatile String message = "";
    private static final String CHANNEL = "route_collection";
    private static final int NOTIFICATION_ID = 1713;
    private static final int APPROACH_RSSI = -75;
    private static final long PASS_WINDOW = 5000;
    private static final long QUIET_WINDOW = 2000;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Set<String> targets = new HashSet<>();
    private final Set<String> recorded = new HashSet<>();
    private final Map<String, Pass> pending = new HashMap<>();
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
        if (intent == null || STOP.equals(intent.getAction())) {
            finish("센서 수집을 중단했습니다.");
            return START_NOT_STICKY;
        }
        for (String sensor : new ArrayList<>(pending.keySet())) save(sensor);
        releaseScan();
        targets.clear();
        recorded.clear();
        pending.clear();
        ArrayList<String> sensors = intent.getStringArrayListExtra("sensors");
        if (sensors != null) {
            for (String sensor : sensors) if (SensorAdvertisement.supports(sensor)) targets.add(sensor);
        }
        arrival = intent.getStringExtra("arrival");
        long duration = Math.max(1500L, intent.getIntExtra("seconds", 0) * 1500L);
        deadline = SystemClock.elapsedRealtime() + duration;
        if (targets.isEmpty()) {
            finish("선택한 경로에 수집 가능한 센서가 없습니다.");
            return START_NOT_STICKY;
        }

        try {
            BluetoothManager manager = getSystemService(BluetoothManager.class);
            scanner = manager.getAdapter() == null ? null : manager.getAdapter().getBluetoothLeScanner();
            if (scanner == null) {
                finish("블루투스를 켜고 다시 시작해 주세요.");
                return START_NOT_STICKY;
            }
            int type = Build.VERSION.SDK_INT >= 31 ? ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
                    : ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION;
            startForeground(NOTIFICATION_ID, notification("수집 중 · 0 / " + targets.size()), type);
            wakeLock = getSystemService(PowerManager.class)
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "CampusComfort:RouteCollection");
            wakeLock.acquire(duration + PASS_WINDOW);
            publish(true, "수집 중 · 0 / " + targets.size());
            scanner.startScan(Collections.singletonList(SensorAdvertisement.FILTER), SensorAdvertisement.SETTINGS, callback);
            handler.postDelayed(tick, 500);
        } catch (RuntimeException error) {
            finish("블루투스 및 위치 권한을 확인해 주세요.");
        }
        return START_NOT_STICKY;
    }

    private void observe(ScanResult result) {
        try {
            String sensor = SensorAdvertisement.sensorName(result);
            if (!targets.contains(sensor) || recorded.contains(sensor)) return;
            int rssi = result.getRssi();
            if (rssi < APPROACH_RSSI) return;
            SensorAdvertisement.Measurement data = SensorAdvertisement.measurement(result);
            if (data == null) return;
            long now = SystemClock.elapsedRealtime();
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

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            long now = SystemClock.elapsedRealtime();
            for (String sensor : new ArrayList<>(pending.keySet())) {
                Pass pass = pending.get(sensor);
                if (now - pass.first >= PASS_WINDOW || now - pass.last >= QUIET_WINDOW) {
                    save(sensor);
                    if (sensor.equals(arrival)) {
                        finish("도착 센서를 감지해 수집을 종료했습니다.");
                        return;
                    }
                }
            }
            if (now >= deadline) {
                finish("예상 안내 시간이 지나 수집을 종료했습니다.");
            } else {
                handler.postDelayed(this, 500);
            }
        }
    };

    private void save(String sensor) {
        Pass pass = pending.remove(sensor);
        if (pass == null || pass.data == null) return;
        recorded.add(sensor);
        SensorUploadQueue.get(this).enqueue(sensor, pass.mac, pass.data, pass.receivedAt, pass.rssi);
        String progress = "수집 중 · " + recorded.size() + " / " + targets.size();
        publish(true, progress);
        getSystemService(NotificationManager.class).notify(NOTIFICATION_ID, notification(progress));
    }

    private void finish(String reason) {
        for (String sensor : new ArrayList<>(pending.keySet())) save(sensor);
        releaseScan();
        publish(false, reason);
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    private void publish(boolean collecting, String text) {
        running = collecting;
        message = text;
        sendBroadcast(new Intent(STATUS).setPackage(getPackageName()));
    }

    private Notification notification(String text) {
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "경로 센서 수집", NotificationManager.IMPORTANCE_LOW));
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
            try { scanner.stopScan(callback); } catch (SecurityException ignored) { }
            scanner = null;
        }
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        wakeLock = null;
    }

    @Override public void onDestroy() {
        releaseScan();
        if (running) publish(false, "센서 수집을 종료했습니다.");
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
}
