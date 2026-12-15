package kr.ac.chungbuk.comfort;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.ContentValues;
import android.content.Context;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.database.DatabaseUtils;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.util.Log;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * 수집 기록을 공용 센서 API로 보내는 대기열. 연결이 없으면 최대 500건을 24시간 보관합니다.
 * 설정 화면에 보여줄 수 있도록 기록별 전송 상태(log)와 누적 통계를 함께 남깁니다.
 */
final class SensorUploadQueue extends SQLiteOpenHelper {
    static final String ENDPOINT = "http://203.255.81.72:10021/sensor/sensing/";
    private static final int JOB_ID = 19281;
    private static final long MAX_AGE = TimeUnit.HOURS.toMillis(24);
    private static final int[] RETRY_SECONDS = {5, 15, 45};
    private static final int LOG_LIMIT = 200;
    private static SensorUploadQueue instance;

    static synchronized SensorUploadQueue get(Context context) {
        if (instance == null) instance = new SensorUploadQueue(context.getApplicationContext());
        return instance;
    }

    private final Context context;
    private final ConnectivityManager connectivity;
    private final JobScheduler jobs;
    private final SharedPreferences stats;
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private ScheduledFuture<?> timer;
    private Network validatedNetwork;

    private SensorUploadQueue(Context context) {
        super(context, "sensor_uploads.db", null, 2);
        this.context = context;
        connectivity = context.getSystemService(ConnectivityManager.class);
        jobs = context.getSystemService(JobScheduler.class);
        stats = context.getSharedPreferences("upload_stats", Context.MODE_PRIVATE);
        connectivity.registerDefaultNetworkCallback(new ConnectivityManager.NetworkCallback() {
            @Override public void onCapabilitiesChanged(Network network, NetworkCapabilities capabilities) {
                if (capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)) {
                    worker.execute(() -> {
                        if (!network.equals(validatedNetwork)) {
                            validatedNetwork = network;
                            retryAll();
                        }
                    });
                }
            }

            @Override public void onLost(Network network) {
                worker.execute(() -> {
                    if (network.equals(validatedNetwork)) validatedNetwork = null;
                });
            }
        });
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE pending (id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE, "
                + "created INTEGER NOT NULL, due INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, log_id INTEGER)");
        createLog(db);
    }

    @Override public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        if (oldVersion < 2) {
            db.execSQL("ALTER TABLE pending ADD COLUMN log_id INTEGER");
            createLog(db);
        }
    }

    private static void createLog(SQLiteDatabase db) {
        // state: pending(대기) · retry(재시도 대기) · sent(전송됨) · dropped(보관 한도 초과) · expired(24시간 경과)
        db.execSQL("CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, sensor TEXT NOT NULL, temp REAL, "
                + "co2 INTEGER, measured INTEGER, rssi INTEGER, created INTEGER NOT NULL, state TEXT NOT NULL, "
                + "updated INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, detail TEXT)");
    }

    void resume() {
        worker.execute(this::drain);
    }

    /** 설정 화면의 "지금 다시 전송": 대기 중인 기록의 재시도 간격을 초기화하고 바로 보냅니다. */
    void retryNow() {
        worker.execute(this::retryAll);
    }

    private void retryAll() {
        getWritableDatabase().execSQL("UPDATE pending SET due=MIN(due,?), attempts=0",
                new Object[]{System.currentTimeMillis()});
        drain();
    }

    void enqueue(String sensor, String mac, SensorAdvertisement.Measurement data, long receivedAt, int rssi) {
        worker.execute(() -> {
            // 센서 시계가 맞지 않으면(0, 수신 시각과 하루 넘게 차이) 휴대폰 수신 시각을 씁니다.
            long measured = Math.abs(data.measuredAt - receivedAt) > 86_400 ? receivedAt : data.measuredAt;
            String url = Uri.parse(ENDPOINT).buildUpon()
                    .appendQueryParameter("mac", mac).appendQueryParameter("sensor", sensor)
                    .appendQueryParameter("sender", sender(context)).appendQueryParameter("mode", "mobile")
                    .appendQueryParameter("temp", Double.toString(data.temperature))
                    .appendQueryParameter("co2", Integer.toString(data.co2))
                    .appendQueryParameter("time", Long.toString(measured))
                    .appendQueryParameter("rssi", Integer.toString(rssi)).toString();
            SQLiteDatabase db = getWritableDatabase();
            long now = System.currentTimeMillis();
            db.beginTransaction();
            try {
                ContentValues entry = new ContentValues();
                entry.put("sensor", sensor);
                entry.put("temp", data.temperature);
                entry.put("co2", data.co2);
                entry.put("measured", measured);
                entry.put("rssi", rssi);
                entry.put("created", now);
                entry.put("updated", now);
                entry.put("state", "pending");
                long logId = db.insert("log", null, entry);
                ContentValues row = new ContentValues();
                row.put("url", url);
                row.put("created", now);
                row.put("due", now);
                row.put("log_id", logId);
                if (db.insertWithOnConflict("pending", null, row, SQLiteDatabase.CONFLICT_IGNORE) == -1) {
                    db.delete("log", "id=?", new String[]{Long.toString(logId)});   // 이미 대기 중인 같은 기록
                }
                String overflow = "SELECT id FROM pending ORDER BY id DESC LIMIT -1 OFFSET 500";
                db.execSQL("UPDATE log SET state='dropped', updated=?, detail='보관 한도 500건 초과' "
                        + "WHERE id IN (SELECT log_id FROM pending WHERE id IN (" + overflow + "))", new Object[]{now});
                db.execSQL("DELETE FROM pending WHERE id IN (" + overflow + ")");
                db.execSQL("DELETE FROM log WHERE id IN (SELECT id FROM log ORDER BY id DESC LIMIT -1 OFFSET "
                        + LOG_LIMIT + ")");
                db.setTransactionSuccessful();
            } finally {
                db.endTransaction();
            }
            scheduleJob(15000);
            drain();
        });
    }

    static String sender(Context context) {
        SharedPreferences prefs = context.getSharedPreferences("sensor_identity", Context.MODE_PRIVATE);
        String sender = prefs.getString("sender", null);
        if (sender == null) {
            sender = UUID.randomUUID().toString();
            prefs.edit().putString("sender", sender).commit();
        }
        return sender;
    }

    private void drain() {
        drain(true);
    }

    private void drain(boolean schedule) {
        if (timer != null) timer.cancel(false);
        SQLiteDatabase db = getWritableDatabase();
        long now = System.currentTimeMillis();
        db.execSQL("UPDATE log SET state='expired', updated=?, detail='24시간 동안 전송하지 못함' "
                + "WHERE id IN (SELECT log_id FROM pending WHERE created<=?)", new Object[]{now, now - MAX_AGE});
        db.delete("pending", "created<=?", new String[]{Long.toString(now - MAX_AGE)});
        if (!CollectionSettings.load(context).upload) {
            if (schedule) jobs.cancel(JOB_ID);   // 전송 일시 정지: 기록은 보관만 합니다.
            return;
        }
        long id;
        String url;
        long due;
        int attempts;
        long logId;
        try (Cursor entry = db.rawQuery("SELECT id,url,due,attempts,log_id FROM pending ORDER BY due,id LIMIT 1", null)) {
            if (!entry.moveToFirst()) {
                if (schedule) jobs.cancel(JOB_ID);
                return;
            }
            id = entry.getLong(0);
            url = entry.getString(1);
            due = entry.getLong(2);
            attempts = entry.getInt(3);
            logId = entry.isNull(4) ? -1 : entry.getLong(4);
        }
        NetworkCapabilities network = connectivity.getNetworkCapabilities(connectivity.getActiveNetwork());
        if (network == null || !network.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) || due > now) {
            if (schedule) {
                scheduleJob(Math.max(15000, due - now));
                if (due > now) timer = worker.schedule(() -> drain(), due - now, TimeUnit.MILLISECONDS);
            }
            return;
        }
        String error = upload(url);
        long finished = System.currentTimeMillis();
        if (error == null) {
            db.delete("pending", "id=?", new String[]{Long.toString(id)});
            db.execSQL("UPDATE log SET state='sent', updated=?, attempts=attempts+1, detail=NULL WHERE id=?",
                    new Object[]{finished, logId});
            stats.edit().putLong("sent", stats.getLong("sent", 0) + 1).putLong("last_success", finished).apply();
        } else {
            long delay = attempts < RETRY_SECONDS.length ? RETRY_SECONDS[attempts] : 300;
            db.execSQL("UPDATE pending SET due=?,attempts=? WHERE id=?",
                    new Object[]{finished + delay * 1000, Math.min(attempts + 1, RETRY_SECONDS.length + 1), id});
            db.execSQL("UPDATE log SET state='retry', updated=?, attempts=attempts+1, detail=? WHERE id=?",
                    new Object[]{finished, error, logId});
            stats.edit().putLong("failed", stats.getLong("failed", 0) + 1).putLong("last_failure", finished)
                    .putString("last_error", error).apply();
        }
        if (schedule) worker.execute(this::drain);
    }

    /** 설정 화면에 표시할 전송 상태. */
    JSONObject status() throws JSONException {
        SQLiteDatabase db = getReadableDatabase();
        JSONObject result = new JSONObject()
                .put("endpoint", ENDPOINT)
                .put("enabled", CollectionSettings.load(context).upload)
                .put("pending", DatabaseUtils.queryNumEntries(db, "pending"))
                .put("sent", stats.getLong("sent", 0))
                .put("failed", stats.getLong("failed", 0))
                .put("lastSuccess", stats.getLong("last_success", 0))
                .put("lastFailure", stats.getLong("last_failure", 0))
                .put("lastError", stats.getString("last_error", ""))
                .put("sender", sender(context))
                .put("network", network());
        JSONArray recent = new JSONArray();
        try (Cursor rows = db.rawQuery("SELECT sensor,temp,co2,measured,rssi,created,state,updated,attempts,detail "
                + "FROM log ORDER BY id DESC LIMIT 30", null)) {
            while (rows.moveToNext()) {
                recent.put(new JSONObject().put("sensor", rows.getString(0)).put("temp", rows.getDouble(1))
                        .put("co2", rows.getInt(2)).put("measured", rows.getLong(3)).put("rssi", rows.getInt(4))
                        .put("created", rows.getLong(5)).put("state", rows.getString(6))
                        .put("updated", rows.getLong(7)).put("attempts", rows.getInt(8))
                        .put("detail", rows.isNull(9) ? JSONObject.NULL : rows.getString(9)));
            }
        }
        return result.put("recent", recent);
    }

    private JSONObject network() throws JSONException {
        NetworkCapabilities caps = connectivity.getNetworkCapabilities(connectivity.getActiveNetwork());
        if (caps == null) return new JSONObject().put("state", "none").put("label", "네트워크 연결 없음");
        String type = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ? "Wi-Fi"
                : caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ? "모바일 데이터" : "기타 네트워크";
        boolean validated = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED);
        return new JSONObject().put("state", validated ? "online" : "limited").put("type", type)
                .put("label", type + (validated ? " · 인터넷 연결됨" : " · 인터넷 확인 안 됨 (전송 대기)"));
    }

    private void scheduleJob(long delay) {
        if (jobs.getPendingJob(JOB_ID) == null) {
            jobs.schedule(new JobInfo.Builder(JOB_ID, new ComponentName(context, UploadJob.class))
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
                    .setMinimumLatency(delay).build());
        }
    }

    /** 전송 성공이면 null, 실패면 화면에 보여줄 사유를 돌려줍니다. */
    private static String upload(String url) {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(url).openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(3000);
            connection.setReadTimeout(3000);
            connection.setRequestProperty("Accept", "application/json");
            int status = connection.getResponseCode();
            if (status < 200 || status >= 300) {
                Log.w("SensorUploadQueue", "Upload returned HTTP " + status);
                return "서버 응답 HTTP " + status;
            }
            try (java.io.InputStream body = connection.getInputStream();
                 java.io.ByteArrayOutputStream buffer = new java.io.ByteArrayOutputStream()) {
                byte[] chunk = new byte[1024];
                int count;
                while ((count = body.read(chunk)) != -1) {
                    if (buffer.size() + count > 8192) return "응답이 너무 큽니다";
                    buffer.write(chunk, 0, count);
                }
                String reply = new String(buffer.toByteArray(), StandardCharsets.UTF_8).trim();
                if (reply.startsWith("{")) {
                    JSONObject json = new JSONObject(reply);
                    boolean ok = !failed(json.optString("result")) && !failed(json.optString("status"))
                            && json.optBoolean("success", true);
                    return ok ? null : "서버가 거부함: " + reply.substring(0, Math.min(80, reply.length()));
                }
                return failed(reply) ? "서버가 거부함: " + reply : null;
            }
        } catch (IOException | JSONException error) {
            Log.w("SensorUploadQueue", "Upload pending: " + error.getClass().getSimpleName());
            return error instanceof java.net.SocketTimeoutException ? "응답 시간 초과"
                    : error instanceof java.net.UnknownHostException ? "서버 주소를 찾을 수 없음"
                    : error instanceof java.net.ConnectException ? "서버에 연결할 수 없음"
                    : "통신 오류 (" + error.getClass().getSimpleName() + ")";
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static boolean failed(String value) {
        return value.equalsIgnoreCase("fail") || value.equalsIgnoreCase("failed")
                || value.equalsIgnoreCase("error") || value.equalsIgnoreCase("false");
    }

    public static final class UploadJob extends JobService {
        @Override public boolean onStartJob(JobParameters params) {
            SensorUploadQueue queue = get(this);
            queue.worker.execute(() -> {
                queue.drain(false);
                jobFinished(params, false);
                queue.drain();
            });
            return true;
        }

        @Override public boolean onStopJob(JobParameters params) {
            return true;
        }
    }
}
