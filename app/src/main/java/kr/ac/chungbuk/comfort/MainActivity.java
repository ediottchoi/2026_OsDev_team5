package kr.ac.chungbuk.comfort;

import android.app.Activity;
import android.os.Bundle;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private WebView view;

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
        setContentView(view);
        view.loadUrl("file:///android_asset/index.html");
    }

    @Override protected void onDestroy() {
        executor.shutdownNow();
        view.removeJavascriptInterface("CampusServer");
        view.destroy();
        super.onDestroy();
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

