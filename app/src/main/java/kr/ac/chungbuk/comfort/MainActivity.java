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
    private WebView view;

    private final BroadcastReceiver collectionStatus = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) { showCollectionStatus(); }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        view = new WebView(this);
        view.setOnApplyWindowInsetsListener((v, insets) -> {
            if (android.os.Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars());
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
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
        setContentView(view);
        IntentFilter filter = new IntentFilter(RouteCollectionService.STATUS);
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(collectionStatus, filter, Context.RECEIVER_NOT_EXPORTED);
        else registerReceiver(collectionStatus, filter);
        SensorUploadQueue.get(this).resume();
        view.loadUrl("file:///android_asset/index.html");
    }

    @Override protected void onResume() {
        super.onResume();
        if (view != null) showCollectionStatus();
    }

    @Override protected void onStop() {
        if (locationListener != null) {
            completeLocationLookup(null, "현재 위치 검색이 중단됐습니다.");
        }
        super.onStop();
    }

    @Override protected void onDestroy() {
        cancelLocationLookup();
        unregisterReceiver(collectionStatus);
        executor.shutdownNow();
        view.removeJavascriptInterface("CampusServer");
        view.removeJavascriptInterface("CampusBluetooth");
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
                    if (targets.isEmpty()) {
                        bleMessage("이 경로에는 수집 가능한 BLE 센서가 없습니다.");
                        return;
                    }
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
                    if (!path.matches("/api/v1/(routes/recommend|sensors/latest|sensors/sensor%20[0-9]{2}/trend\\?day_type=(weekday|weekend))")) {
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

