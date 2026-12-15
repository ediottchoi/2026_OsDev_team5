package kr.ac.chungbuk.comfort;

import android.content.Context;
import android.content.pm.PackageManager;

/** 설정 화면 하단의 앱 버전 표시용. */
final class BuildConfigInfo {
    private BuildConfigInfo() { }

    static String version(Context context) {
        try {
            return context.getPackageManager().getPackageInfo(context.getPackageName(), 0).versionName;
        } catch (PackageManager.NameNotFoundException error) {
            return "";
        }
    }
}
