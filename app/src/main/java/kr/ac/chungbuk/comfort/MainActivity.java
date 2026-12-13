package kr.ac.chungbuk.comfort;

import android.Manifest;
import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.bluetooth.le.BluetoothLeScanner;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.location.LocationRequest;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private static final int LOCATION_TIMEOUT_MS = 25000;
    private static final int GOOD_LOCATION_ACCURACY_M = 40;
    private static final int MAX_LOCATION_ACCURACY_M = 70;
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final Handler locationHandler = new Handler(Looper.getMainLooper());
    private int locationLookup;
    private LocationListener locationListener;
    private Location bestLocation;
    private Runnable pendingBluetoothAction;
    private boolean pageReady;
    private LocationListener trackingListener;
    private Location lastTracked;     // 길 안내 중 마지막으로 웹에 보낸 위치
    private boolean trackingWanted;   // 권한 창이 떠 있는 동안 안내를 종료하면 허용 후에도 추적을 시작하지 않습니다.
    private WebView view;

    private final BroadcastReceiver collectionStatus = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) { showCollectionStatus(); }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        view = new WebView(this);
        // Android 15(targetSdk 35)부터 앱이 상태창·내비게이션 바 밑까지 그려집니다.
        // WebView 자체의 padding은 웹 내용에 적용되지 않으므로, 감싸는 레이아웃에 시스템 바 크기만큼 여백을 줍니다.
        android.widget.FrameLayout root = new android.widget.FrameLayout(this);
        root.setBackgroundColor(android.graphics.Color.WHITE);   // 상태창 영역은 기본 상태창처럼 흰 바탕
        root.addView(view, new android.widget.FrameLayout.LayoutParams(
                android.view.ViewGroup.LayoutParams.MATCH_PARENT, android.view.ViewGroup.LayoutParams.MATCH_PARENT));
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout());
                android.graphics.Insets ime = insets.getInsets(WindowInsets.Type.ime());
                v.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, ime.bottom));
            } else {
                v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return insets;
        });
        view.getSettings().setJavaScriptEnabled(true);
        view.getSettings().setAllowContentAccess(false);
        view.getSettings().setDomStorageEnabled(true);
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, android.webkit.WebResourceRequest request) {
                if (request.getUrl().toString().startsWith("https://www.openstreetmap.org/copyright")) {
                    startActivity(new android.content.Intent(android.content.Intent.ACTION_VIEW, request.getUrl()));
                }
                return true;
            }
        });
        view.addJavascriptInterface(new Transport(), "CampusServer");
        view.addJavascriptInterface(new BluetoothActions(), "CampusBluetooth");
        view.addJavascriptInterface(new SettingsBridge(), "CampusSettings");
        setContentView(root);
        // 흰 상태창 위에서 시계·배터리 아이콘이 보이도록 어두운 아이콘을 씁니다.
        if (Build.VERSION.SDK_INT >= 30) {
            android.view.WindowInsetsController bars = getWindow().getInsetsController();
            if (bars != null) {
                int dark = android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | android.view.WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                bars.setSystemBarsAppearance(dark, dark);
            }
        } else {
            getWindow().setStatusBarColor(android.graphics.Color.WHITE);
            getWindow().getDecorView().setSystemUiVisibility(android.view.View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        }
        IntentFilter filter = new IntentFilter(RouteCollectionService.STATUS);
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(collectionStatus, filter, Context.RECEIVER_NOT_EXPORTED);
        else registerReceiver(collectionStatus, filter);
        SensorUploadQueue.get(this).resume();
        view.loadUrl("file:///android_asset/index.html");
    }

    @Override protected void onResume() {
        super.onResume();
        if (view != null) showCollectionStatus();
        // 블루투스·위치를 나중에 켜고 돌아온 경우 권한 요청 없이 자동 수집을 다시 시도합니다.
        if (pageReady && hasScanPermissions() && !RouteCollectionService.running) startAmbientCollection();
    }

    /** 아래 팝업(추천 이유 · 현재 기온·CO₂)이나 설정 화면이 열려 있으면 뒤로 가기로 그 창만 닫습니다. */
    @SuppressWarnings("deprecation")
    @Override public void onBackPressed() {
        view.evaluateJavascript("!!((window.closePopup && window.closePopup())"
                + " || (window.closeSettings && window.closeSettings()))", closed -> {
            if (!"true".equals(closed)) super.onBackPressed();
        });
    }

    @Override protected void onStop() {
        if (locationListener != null) {
            completeLocationLookup(null, "현재 위치 검색이 중단됐습니다.");
        }
        super.onStop();
    }

    @Override protected void onDestroy() {
        cancelLocationLookup();
        stopTrackingNow();
        unregisterReceiver(collectionStatus);
        executor.shutdownNow();
        view.removeJavascriptInterface("CampusServer");
        view.removeJavascriptInterface("CampusBluetooth");
        view.removeJavascriptInterface("CampusSettings");
        view.destroy();
        super.onDestroy();
    }

    private void script(String javascript) {
        if (!isDestroyed()) view.evaluateJavascript(
                "if (typeof window." + javascript.substring(0, javascript.indexOf('(')) + " === 'function') { "
                        + javascript + "; }", null);
    }

    private void showCollectionStatus() {
        script("receiveCollectionStatus(" + RouteCollectionService.running + ","
                + JSONObject.quote(RouteCollectionService.message) + ")");
    }

    private void bleMessage(String text) {
        script("receiveCollectionStatus(" + RouteCollectionService.running + "," + JSONObject.quote(text) + ")");
    }

    private String[] scanPermissions() {
        if (Build.VERSION.SDK_INT >= 31) {
            return new String[]{Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT,
                    Manifest.permission.ACCESS_FINE_LOCATION};
        }
        return new String[]{Manifest.permission.ACCESS_FINE_LOCATION};
    }

    private boolean hasScanPermissions() {
        for (String permission : scanPermissions()) {
            if (checkSelfPermission(permission) != PackageManager.PERMISSION_GRANTED) return false;
        }
        return true;
    }

    private void withBluetooth(Runnable action) {
        if (pendingBluetoothAction != null) return;
        if (!hasScanPermissions()) {
            pendingBluetoothAction = action;
            bleMessage("센서 검색을 사용하려면 블루투스와 위치 권한을 허용해 주세요.");
            ArrayList<String> permissions = new ArrayList<>();
            Collections.addAll(permissions, scanPermissions());
            permissions.add(Manifest.permission.ACCESS_COARSE_LOCATION);
            if (Build.VERSION.SDK_INT >= 33) {
                permissions.add(Manifest.permission.POST_NOTIFICATIONS);
            }
            requestPermissions(permissions.toArray(new String[0]), 1);
        } else if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                && !getPreferences(MODE_PRIVATE).getBoolean("notificationsRequested", false)) {
            getPreferences(MODE_PRIVATE).edit().putBoolean("notificationsRequested", true).apply();
            pendingBluetoothAction = action;
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        } else {
            action.run();
        }
    }

    @Override public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == 3) {
            if (!trackingWanted) return;
            if (hasFineLocation()) startTrackingNow();
            else script("receiveTrackingError(" + JSONObject.quote("길 안내에는 정확한 위치 권한이 필요합니다.") + ")");
            return;
        }
        if (requestCode == 2) {
            if (locationLookup == 0) return;
            if (hasFineLocation()) findCurrentLocation();
            else completeLocationLookup(null, "앱에 정확한 위치 권한을 허용해 주세요.");
            return;
        }
        if (requestCode != 1) return;
        Runnable action = pendingBluetoothAction;
        pendingBluetoothAction = null;
        if (hasScanPermissions()) {
            if (action != null) action.run();
        } else {
            bleMessage("센서 검색 권한이 필요합니다. 경로는 지도에서 직접 선택할 수 있습니다.");
        }
    }

    private void startAmbientCollection() {
        if (!CollectionSettings.load(this).autoCollect) return;
        if (RouteCollectionService.running) {
            showCollectionStatus();
            return;
        }
        withBluetooth(() -> {
            try {
                scanner();
                startForegroundService(new Intent(this, RouteCollectionService.class)
                        .setAction(RouteCollectionService.AMBIENT));
            } catch (Exception error) {
                bleMessage(error.getMessage() == null ? "자동 센서 수집을 시작할 수 없습니다."
                        : "자동 수집 대기 중 · " + error.getMessage());
            }
        });
    }

    private BluetoothLeScanner scanner() {
        BluetoothAdapter adapter = getSystemService(BluetoothManager.class).getAdapter();
        if (adapter == null || !adapter.isEnabled()) {
            throw new IllegalStateException("블루투스를 켜 주세요.");
        }
        if (!getSystemService(LocationManager.class).isLocationEnabled()) {
            throw new IllegalStateException("센서로 위치를 찾으려면 휴대폰 위치를 켜 주세요.");
        }
        BluetoothLeScanner scanner = adapter.getBluetoothLeScanner();
        if (scanner == null) throw new IllegalStateException("BLE 검색을 사용할 수 없습니다.");
        return scanner;
    }

    // ───────── 길 안내용 연속 위치 추적 ─────────
    private void startTrackingNow() {
        stopTrackingNow();
        LocationManager manager = getSystemService(LocationManager.class);
        if (!manager.isLocationEnabled()) {
            script("receiveTrackingError(" + JSONObject.quote("휴대폰 설정에서 위치 서비스를 켜 주세요.") + ")");
            return;
        }
        lastTracked = null;
        trackingListener = new LocationListener() {
            @Override public void onLocationChanged(Location location) {
                if (this != trackingListener || location == null || !newerTrackedFix(location)) return;
                lastTracked = location;
                script("receiveTrackedLocation(" + location.getLatitude() + "," + location.getLongitude() + ","
                        + (location.hasAccuracy() ? Math.round(location.getAccuracy()) : 30) + ","
                        + (location.hasBearing() ? location.getBearing() : -1) + ","
                        + (location.hasSpeed() ? location.getSpeed() : -1) + ")");
            }
            @Override public void onProviderEnabled(String provider) { }
            @Override public void onProviderDisabled(String provider) { }
            @Override public void onStatusChanged(String provider, int status, Bundle extras) { }
        };
        // 걷는 움직임이 바로 보이도록 GPS를 직접 쓰고, 실내 등 GPS가 약할 때를 위해 융합 위치(고정밀)나 네트워크 위치를 함께 받습니다.
        // 융합 위치를 기본값(균형 모드)으로 받으면 와이파이·기지국 위치만 드물게 와서 이동이 거의 반영되지 않습니다.
        ArrayList<String> providers = new ArrayList<>();
        providers.add(LocationManager.GPS_PROVIDER);
        if (Build.VERSION.SDK_INT >= 31) providers.add(LocationManager.FUSED_PROVIDER);
        else providers.add(LocationManager.NETWORK_PROVIDER);
        boolean requested = false;
        for (String provider : providers) {
            if (!manager.isProviderEnabled(provider)) continue;
            try {
                if (Build.VERSION.SDK_INT >= 31) {
                    manager.requestLocationUpdates(provider,
                            new LocationRequest.Builder(1000).setQuality(LocationRequest.QUALITY_HIGH_ACCURACY)
                                    .setMinUpdateIntervalMillis(500).setMinUpdateDistanceMeters(0).build(),
                            getMainExecutor(), trackingListener);
                } else {
                    manager.requestLocationUpdates(provider, 1000, 0, trackingListener, Looper.getMainLooper());
                }
                Location last = manager.getLastKnownLocation(provider);
                if (last != null && SystemClock.elapsedRealtimeNanos() - last.getElapsedRealtimeNanos() < 10_000_000_000L) {
                    trackingListener.onLocationChanged(last);
                }
                requested = true;
            } catch (IllegalArgumentException | SecurityException ignored) { }
        }
        if (!requested) {
            stopTrackingNow();
            script("receiveTrackingError(" + JSONObject.quote("현재 위치를 받을 수 없습니다. GPS 설정을 확인해 주세요.") + ")");
            return;
        }
        getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);   // 안내 중 화면 유지
    }

    /**
     * GPS와 융합 위치를 함께 받으므로, 이미 보낸 것보다 오래된 위치나
     * 1초 안에 들어온 훨씬 부정확한 위치(예: GPS 직후의 기지국 위치)는 버려 화살표가 튀지 않게 합니다.
     */
    private boolean newerTrackedFix(Location location) {
        if (lastTracked == null) return true;
        long gapNanos = location.getElapsedRealtimeNanos() - lastTracked.getElapsedRealtimeNanos();
        if (gapNanos <= 0) return false;
        if (gapNanos < 1_000_000_000L && location.hasAccuracy() && lastTracked.hasAccuracy()
                && location.getAccuracy() > lastTracked.getAccuracy() + 10) return false;
        return true;   // 1초가 지나면 덜 정확한 위치라도 보내, GPS가 끊겨도 이동은 계속 보이게 합니다.
    }

    private void stopTrackingNow() {
        if (trackingListener != null) {
            try {
                getSystemService(LocationManager.class).removeUpdates(trackingListener);
            } catch (SecurityException ignored) { }
            trackingListener = null;
        }
        getWindow().clearFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }

    private boolean hasFineLocation() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private void findCurrentLocation() {
        if (!hasFineLocation()) {
            locationProgress("앱에 정확한 위치 권한을 허용해 주세요.", false);
            requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION}, 2);
            return;
        }
        LocationManager manager = getSystemService(LocationManager.class);
        if (!manager.isLocationEnabled()) {
            completeLocationLookup(null, "휴대폰 설정에서 위치 서비스를 켜 주세요.");
            return;
        }
        bestLocation = null;
        locationListener = new LocationListener() {
            @Override public void onLocationChanged(Location location) {
                if (this != locationListener) return;
                considerLocation(location, 15000);
                if (bestLocation != null && bestLocation.getAccuracy() <= GOOD_LOCATION_ACCURACY_M) {
                    completeLocationLookup(bestLocation, "");
                }
            }
            @Override public void onProviderEnabled(String provider) { }
            @Override public void onProviderDisabled(String provider) { }
            @Override public void onStatusChanged(String provider, int status, Bundle extras) { }
        };
        locationProgress("현재 위치를 찾는 중입니다. 가까운 실외에서는 더 빨리 잡을 수 있어요.", true);
        boolean requested = false;
        ArrayList<String> providers = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= 31) providers.add(LocationManager.FUSED_PROVIDER);
        providers.add(LocationManager.GPS_PROVIDER);
        providers.add(LocationManager.NETWORK_PROVIDER);
        for (String provider : providers) {
            if (!manager.isProviderEnabled(provider)) continue;
            try {
                considerLocation(manager.getLastKnownLocation(provider), 10000);
                manager.requestLocationUpdates(provider, 500, 0, locationListener, Looper.getMainLooper());
                requested = true;
            } catch (IllegalArgumentException | SecurityException ignored) { }
        }
        if (bestLocation != null && bestLocation.getAccuracy() <= GOOD_LOCATION_ACCURACY_M) {
            completeLocationLookup(bestLocation, "");
            return;
        }
        if (!requested) {
            completeLocationLookup(null, "현재 위치를 가져올 수 없습니다. 위치 권한과 GPS 설정을 확인해 주세요.");
            return;
        }
        locationHandler.postDelayed(() -> {
            if (bestLocation == null) {
                completeLocationLookup(null, "휴대폰에서 위치 신호를 받지 못했습니다. 실외에서 다시 시도해 주세요.");
            } else if (bestLocation.getAccuracy() > MAX_LOCATION_ACCURACY_M) {
                completeLocationLookup(null, "위치 오차가 약 " + Math.round(bestLocation.getAccuracy())
                        + "m라 출발지를 정하기 어렵습니다.");
            } else {
                completeLocationLookup(bestLocation, "");
            }
        }, LOCATION_TIMEOUT_MS);
    }

    private void considerLocation(Location location, long maxAgeMs) {
        if (location == null || !location.hasAccuracy()) return;
        long ageMs = (SystemClock.elapsedRealtimeNanos() - location.getElapsedRealtimeNanos()) / 1_000_000L;
        if (ageMs < 0 || ageMs > maxAgeMs) return;
        if (bestLocation == null || location.getAccuracy() < bestLocation.getAccuracy()) bestLocation = location;
    }

    private void locationProgress(String message, boolean searching) {
        script("receiveLocationProgress(" + locationLookup + "," + JSONObject.quote(message) + "," + searching + ")");
    }

    private void completeLocationLookup(Location location, String message) {
        int id = locationLookup;
        cancelLocationLookup();
        if (id == 0) return;
        String coordinates = location == null ? "null"
                : "[" + location.getLatitude() + "," + location.getLongitude() + "]";
        int accuracy = location == null ? 0 : Math.round(location.getAccuracy());
        script("receiveCurrentLocation(" + id + "," + coordinates + "," + JSONObject.quote(message) + "," + accuracy + ")");
    }

    private void cancelLocationLookup() {
        locationLookup = 0;
        locationHandler.removeCallbacksAndMessages(null);
        if (locationListener != null) {
            try {
                getSystemService(LocationManager.class).removeUpdates(locationListener);
            } catch (SecurityException ignored) { }
            locationListener = null;
        }
        bestLocation = null;
    }

    final class BluetoothActions {
        @JavascriptInterface public void findCurrentLocation(int id) {
            runOnUiThread(() -> {
                cancelLocationLookup();
                locationLookup = id;
                MainActivity.this.findCurrentLocation();
            });
        }

        /** 앱을 열 때 권한 창을 겹쳐 띄우지 않도록, 위치 권한이 이미 있을 때만 출발지를 자동으로 찾습니다. */
        @JavascriptInterface public boolean hasLocationPermission() {
            return hasFineLocation();
        }

        @JavascriptInterface public void cancelCurrentLocation() {
            runOnUiThread(MainActivity.this::cancelLocationLookup);
        }

        @JavascriptInterface public void startRoute(String routeJson) {
            runOnUiThread(() -> withBluetooth(() -> {
                try {
                    JSONObject route = new JSONObject(routeJson);
                    JSONArray ids = route.getJSONArray("sensor_ids");
                    ArrayList<String> targets = new ArrayList<>();
                    for (int index = 0; index < ids.length(); index++) {
                        String sensor = ids.getString(index);
                        if (SensorAdvertisement.supports(sensor)) targets.add(sensor);
                    }
                    // 경로에 매핑된 센서가 없어도 지나가는 모든 센서를 수집하므로 그대로 시작합니다.
                    scanner();
                    Intent intent = new Intent(MainActivity.this, RouteCollectionService.class);
                    intent.putStringArrayListExtra("sensors", targets);
                    intent.putExtra("arrival", route.optString("arrival_sensor_id", ""));
                    intent.putExtra("seconds", route.getInt("estimated_time_sec"));
                    startForegroundService(intent);
                } catch (Exception error) {
                    bleMessage(error.getMessage() == null ? "센서 수집을 시작할 수 없습니다." : error.getMessage());
                }
            }));
        }

        /** 앱 화면이 준비되면 호출됩니다. 자동 수집이 켜져 있으면 경로 안내 없이도 센서 수집을 시작합니다. */
        @JavascriptInterface public void startAmbient() {
            runOnUiThread(() -> {
                pageReady = true;
                startAmbientCollection();
            });
        }

        /** 길 안내 시작: 1초 간격으로 위치를 receiveTrackedLocation(위도, 경도, 오차, 방향, 속도)으로 보냅니다. */
        @JavascriptInterface public void startTracking() {
            runOnUiThread(() -> {
                trackingWanted = true;
                if (hasFineLocation()) startTrackingNow();
                else requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION}, 3);
            });
        }

        @JavascriptInterface public void stopTracking() {
            runOnUiThread(() -> {
                trackingWanted = false;
                stopTrackingNow();
            });
        }

        /** 길 안내 종료: 경로 수집만 끝내고 자동 수집은 유지합니다. */
        @JavascriptInterface public void endRoute() {
            runOnUiThread(() -> {
                if (RouteCollectionService.running && !RouteCollectionService.ambient) startService(
                        new Intent(MainActivity.this, RouteCollectionService.class).setAction(RouteCollectionService.END_ROUTE));
            });
        }

        @JavascriptInterface public void stopRoute() {
            runOnUiThread(() -> {
                if (RouteCollectionService.running) startService(
                        new Intent(MainActivity.this, RouteCollectionService.class).setAction(RouteCollectionService.STOP));
            });
        }

        @JavascriptInterface public void status() {
            runOnUiThread(MainActivity.this::showCollectionStatus);
        }
    }

    /** 상단 패널·설정 화면용 브리지. 설정 값과 수집·전송 상태를 JSON으로 주고받습니다. */
    final class SettingsBridge {
        @JavascriptInterface public String load() {
            try {
                return CollectionSettings.load(MainActivity.this).toJson().toString();
            } catch (JSONException error) {
                return "{}";
            }
        }

        /** 변경된 항목만 담은 JSON을 받아 저장하고 바로 적용합니다. 저장된 전체 설정을 돌려줍니다. */
        @JavascriptInterface public String save(String changes) {
            try {
                CollectionSettings previous = CollectionSettings.load(MainActivity.this);
                CollectionSettings next = CollectionSettings.fromJson(MainActivity.this, new JSONObject(changes));
                next.save(MainActivity.this);
                runOnUiThread(() -> apply(previous, next));
                return next.toJson().toString();
            } catch (JSONException error) {
                return load();
            }
        }

        @JavascriptInterface public String status() {
            try {
                JSONObject collection = new JSONObject()
                        .put("running", RouteCollectionService.running)
                        .put("mode", !RouteCollectionService.running ? "stopped"
                                : RouteCollectionService.ambient ? "ambient" : "route")
                        .put("message", RouteCollectionService.message)
                        .put("saved", RouteCollectionService.savedCount)
                        .put("startedAt", RouteCollectionService.startedAt)
                        .put("permissions", hasScanPermissions());
                return new JSONObject().put("collection", collection)
                        .put("upload", SensorUploadQueue.get(MainActivity.this).status())
                        .put("nearby", RouteCollectionService.nearby())
                        .put("version", BuildConfigInfo.version(MainActivity.this)).toString();
            } catch (JSONException error) {
                return "{}";
            }
        }

        @JavascriptInterface public void retryUploads() {
            SensorUploadQueue.get(MainActivity.this).retryNow();
        }

        @JavascriptInterface public void startCollection() {
            runOnUiThread(() -> {
                pageReady = true;
                CollectionSettings settings = CollectionSettings.load(MainActivity.this);
                if (!settings.autoCollect) {
                    settings.autoCollect = true;
                    settings.save(MainActivity.this);
                }
                startAmbientCollection();
            });
        }

        @JavascriptInterface public void stopCollection() {
            runOnUiThread(() -> {
                if (RouteCollectionService.running) startService(new Intent(MainActivity.this,
                        RouteCollectionService.class).setAction(RouteCollectionService.STOP));
            });
        }
    }

    private void apply(CollectionSettings previous, CollectionSettings next) {
        if (!next.autoCollect) {
            if (RouteCollectionService.running && RouteCollectionService.ambient) startService(
                    new Intent(this, RouteCollectionService.class).setAction(RouteCollectionService.STOP));
        } else if (!RouteCollectionService.running) {
            startAmbientCollection();
        } else if (RouteCollectionService.ambient && (!previous.scanMode.equals(next.scanMode)
                || previous.rssiThreshold != next.rssiThreshold || previous.cooldownMinutes != next.cooldownMinutes
                || !previous.aliases.equals(next.aliases))) {
            // 검색 모드 등은 스캔을 다시 시작해야 반영됩니다.
            startForegroundService(new Intent(this, RouteCollectionService.class)
                    .setAction(RouteCollectionService.AMBIENT).putExtra(RouteCollectionService.EXTRA_RESTART, true));
        }
        if (next.upload != previous.upload) SensorUploadQueue.get(this).resume();
    }

    final class Transport {
        @JavascriptInterface public void request(int id, String base, String path, String body) {
            executor.execute(() -> {
                String reply = "{\"status\":\"ERROR\",\"message\":\"서버에 연결할 수 없습니다.\"}";
                int tries = body.isEmpty() ? 1 : 4;
                try {
                    URL address = new URL(base);
                    String host = address.getHost();
                    boolean local = host.matches("(192\\.168|172\\.(1[6-9]|2[0-9]|3[01]))\\.\\d{1,3}\\.\\d{1,3}")
                            || host.matches("10\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}");
                    if ((!address.getProtocol().equals("https") && !(address.getProtocol().equals("http") && local))
                            || address.getUserInfo() != null || address.getQuery() != null
                            || !address.getPath().isEmpty()) {
                        throw new IllegalArgumentException();
                    }
                    if (!path.matches("/api/v1/(routes/recommend|scenarios|sensors/latest|sensors/sensor%20[0-9]{2}/trend\\?day_type=(weekday|weekend))")) {
                        throw new IllegalArgumentException();
                    }
                    for (int attempt = 0; attempt < tries; attempt++) {
                        HttpURLConnection conn = null;
                        try {
                            conn = (HttpURLConnection) new URL(base + path).openConnection();
                            conn.setInstanceFollowRedirects(false);
                            conn.setConnectTimeout(3000);
                            conn.setReadTimeout(3000);
                            if (!body.isEmpty()) {
                                conn.setRequestMethod("POST");
                                conn.setDoOutput(true);
                                conn.setRequestProperty("Content-Type", "application/json");
                                try (java.io.OutputStream out = conn.getOutputStream()) {
                                    out.write(body.getBytes(StandardCharsets.UTF_8));
                                }
                            }
                            int code = conn.getResponseCode();
                            try (InputStream stream = code < 400 ? conn.getInputStream() : conn.getErrorStream()) {
                                if (stream != null) {
                                    java.io.ByteArrayOutputStream bytes = new java.io.ByteArrayOutputStream();
                                    byte[] buffer = new byte[8192];
                                    int read;
                                    while ((read = stream.read(buffer)) != -1) bytes.write(buffer, 0, read);
                                    reply = new String(bytes.toByteArray(), StandardCharsets.UTF_8);
                                }
                            }
                            break;
                        } catch (java.io.IOException failure) {
                            if (Thread.currentThread().isInterrupted()) return;
                        } finally {
                            if (conn != null) conn.disconnect();
                        }
                    }
                } catch (Exception invalid) {
                    reply = "{\"status\":\"ERROR\",\"message\":\"서버 주소를 확인하세요.\"}";
                }
                String data = JSONObject.quote(reply);
                runOnUiThread(() -> {
                    if (!isDestroyed()) view.evaluateJavascript("receive(" + id + "," + data + ")", null);
                });
            });
        }
    }
}


