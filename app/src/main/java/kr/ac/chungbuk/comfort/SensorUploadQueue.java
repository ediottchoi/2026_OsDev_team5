package kr.ac.chungbuk.comfort;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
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
import org.json.JSONException;
import org.json.JSONObject;

final class SensorUploadQueue extends SQLiteOpenHelper {
    private static final int JOB_ID = 19281;
    private static final long MAX_AGE = TimeUnit.HOURS.toMillis(24);
    private static final int[] RETRY_SECONDS = {5, 15, 45};
    private static final String ENDPOINT = "http://203.255.81.72:10021/sensor/sensing/";
    private static SensorUploadQueue instance;

    static synchronized SensorUploadQueue get(Context context) {
        if (instance == null) instance = new SensorUploadQueue(context.getApplicationContext());
        return instance;
    }

    private final Context context;
    private final ConnectivityManager connectivity;
    private final JobScheduler jobs;
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private ScheduledFuture<?> timer;
    private Network validatedNetwork;

    private SensorUploadQueue(Context context) {
        super(context, "sensor_uploads.db", null, 1);
        this.context = context;
        connectivity = context.getSystemService(ConnectivityManager.class);
        jobs = context.getSystemService(JobScheduler.class);
        connectivity.registerDefaultNetworkCallback(new ConnectivityManager.NetworkCallback() {
            @Override public void onCapabilitiesChanged(Network network, NetworkCapabilities capabilities) {
                if (capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)) {
                    worker.execute(() -> {
                        if (!network.equals(validatedNetwork)) {
                            validatedNetwork = network;
                            getWritableDatabase().execSQL("UPDATE pending SET due=MIN(due,?), "
                                            + "attempts=CASE WHEN attempts>=? THEN 0 ELSE attempts END",
                                    new Object[]{System.currentTimeMillis(), RETRY_SECONDS.length + 1});
                            drain();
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
                + "created INTEGER NOT NULL, due INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0)");
    }

    @Override public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) { }

    void resume() {
        worker.execute(this::drain);
    }

    void enqueue(String sensor, String mac, SensorAdvertisement.Measurement data, long receivedAt, int rssi) {
        worker.execute(() -> {
            String sender = context.getSharedPreferences("sensor_identity", Context.MODE_PRIVATE)
                    .getString("sender", null);
            if (sender == null) {
                sender = UUID.randomUUID().toString();
                context.getSharedPreferences("sensor_identity", Context.MODE_PRIVATE)
                        .edit().putString("sender", sender).commit();
            }
            String url = Uri.parse(ENDPOINT).buildUpon()
                    .appendQueryParameter("mac", mac).appendQueryParameter("sensor", sensor)
                    .appendQueryParameter("sender", sender).appendQueryParameter("mode", "mobile")
                    .appendQueryParameter("temp", Double.toString(data.temperature))
                    .appendQueryParameter("co2", Integer.toString(data.co2))
                    .appendQueryParameter("time", Long.toString(data.measuredAt == 0 ? receivedAt : data.measuredAt))
                    .appendQueryParameter("rssi", Integer.toString(rssi)).toString();
            SQLiteDatabase db = getWritableDatabase();
            long now = System.currentTimeMillis();
            ContentValues row = new ContentValues();
            row.put("url", url);
            row.put("created", now);
            row.put("due", now);
            db.beginTransaction();
            try {
                db.insertWithOnConflict("pending", null, row, SQLiteDatabase.CONFLICT_IGNORE);
                db.execSQL("DELETE FROM pending WHERE id IN (SELECT id FROM pending ORDER BY id DESC LIMIT -1 OFFSET 500)");
                db.setTransactionSuccessful();
            } finally {
                db.endTransaction();
            }
            scheduleJob(15000);
            drain();
        });
    }

    private void drain() {
        drain(true);
    }

    private void drain(boolean schedule) {
        if (timer != null) timer.cancel(false);
        SQLiteDatabase db = getWritableDatabase();
        long now = System.currentTimeMillis();
        db.delete("pending", "created<=?", new String[]{Long.toString(now - MAX_AGE)});
        long id;
        String url;
        long due;
        int attempts;
        try (Cursor entry = db.rawQuery("SELECT id,url,due,attempts FROM pending ORDER BY due,id LIMIT 1", null)) {
            if (!entry.moveToFirst()) {
                if (schedule) jobs.cancel(JOB_ID);
                return;
            }
            id = entry.getLong(0);
            url = entry.getString(1);
            due = entry.getLong(2);
            attempts = entry.getInt(3);
        }
        NetworkCapabilities network = connectivity.getNetworkCapabilities(connectivity.getActiveNetwork());
        if (network == null || !network.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) || due > now) {
            if (schedule) {
                scheduleJob(Math.max(15000, due - now));
                if (due > now) timer = worker.schedule(() -> drain(), due - now, TimeUnit.MILLISECONDS);
            }
            return;
        }
        if (upload(url)) {
            db.delete("pending", "id=?", new String[]{Long.toString(id)});
        } else {
            long delay = attempts < RETRY_SECONDS.length ? RETRY_SECONDS[attempts] : 300;
            db.execSQL("UPDATE pending SET due=?,attempts=? WHERE id=?",
                    new Object[]{System.currentTimeMillis() + delay * 1000,
                            Math.min(attempts + 1, RETRY_SECONDS.length + 1), id});
        }
        if (schedule) worker.execute(this::drain);
    }

    private void scheduleJob(long delay) {
        if (jobs.getPendingJob(JOB_ID) == null) {
            jobs.schedule(new JobInfo.Builder(JOB_ID, new ComponentName(context, UploadJob.class))
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
                    .setMinimumLatency(delay).build());
        }
    }

    private static boolean upload(String url) {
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
                return false;
            }
            try (java.io.InputStream body = connection.getInputStream();
                 java.io.ByteArrayOutputStream buffer = new java.io.ByteArrayOutputStream()) {
                byte[] chunk = new byte[1024];
                int count;
                while ((count = body.read(chunk)) != -1) {
                    if (buffer.size() + count > 8192) return false;
                    buffer.write(chunk, 0, count);
                }
                String reply = new String(buffer.toByteArray(), StandardCharsets.UTF_8).trim();
                if (reply.startsWith("{")) {
                    JSONObject json = new JSONObject(reply);
                    return !failed(json.optString("result")) && !failed(json.optString("status"))
                            && json.optBoolean("success", true);
                }
                return !failed(reply);
            }
        } catch (IOException | JSONException error) {
            Log.w("SensorUploadQueue", "Upload pending: " + error.getClass().getSimpleName());
            return false;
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
