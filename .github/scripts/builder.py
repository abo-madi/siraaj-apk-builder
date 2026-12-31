"""Generate a trusted Android WebView wrapper; user-provided URLs are validated and never executed by the build."""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

PACKAGE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
HOST_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", re.IGNORECASE)


class InvalidProject(ValueError):
    pass


def normalize_site_url(raw: str) -> str:
    """Accept only public-looking HTTPS DNS names; never fetch the supplied URL on the build server."""
    if not isinstance(raw, str):
        raise InvalidProject("url_invalid")
    value = raw.strip()
    if not value or len(value) > 2048 or "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in value):
        raise InvalidProject("url_invalid")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise InvalidProject("url_invalid") from None
    if parsed.scheme.lower() != "https" or not hostname or parsed.username is not None or parsed.password is not None:
        raise InvalidProject("url_invalid")
    host = hostname.rstrip(".").lower()
    if not host or ":" in host or re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", host):
        raise InvalidProject("url_invalid")
    if host == "localhost" or any(host.endswith(suffix) for suffix in (".localhost", ".local", ".internal", ".test")):
        raise InvalidProject("url_invalid")
    labels = host.split(".")
    if len(labels) < 2 or any(not label or len(label) > 63 or not HOST_LABEL_RE.fullmatch(label) for label in labels):
        raise InvalidProject("url_invalid")
    if not re.search(r"[a-z]", labels[-1], re.IGNORECASE):
        raise InvalidProject("url_invalid")
    if port not in (None, 443) and not 1 <= port <= 65535:
        raise InvalidProject("url_invalid")
    netloc = host + (f":{port}" if port not in (None, 443) else "")
    return urlunsplit(("https", netloc, parsed.path or "/", parsed.query, parsed.fragment))


def safe_app_name(raw: str) -> str:
    if not isinstance(raw, str):
        raw = ""
    cleaned = "".join(ch for ch in raw if ch.isalnum() or unicodedata.category(ch).startswith("M") or ch in " ._-")
    cleaned = " ".join(cleaned.split()).strip(" ._-")[:42]
    return cleaned or "تطبيقي"


def validate_package_id(package_id: str) -> str:
    if not isinstance(package_id, str) or len(package_id) > 150 or not PACKAGE_RE.fullmatch(package_id):
        raise InvalidProject("package_invalid")
    return package_id


def write_android_project(root: Path, app_name: str, package_id: str, site_url: str, wrapper_root: Path) -> None:
    """Generate fixed Gradle/Java templates; no user-controlled source is interpolated as code."""
    package_id = validate_package_id(package_id)
    site_url = normalize_site_url(site_url)
    safe_name = safe_app_name(app_name)
    for path in ("app/src/main/java/com/siraaj/webapk", "app/src/main/res/values"):
        (root / path).mkdir(parents=True, exist_ok=True)
    (root / "settings.gradle").write_text("""pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }
dependencyResolutionManagement { repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS); repositories { google(); mavenCentral() } }
rootProject.name = 'SiraajApp'
include ':app'
""", encoding="utf-8")
    (root / "build.gradle").write_text("plugins { id 'com.android.application' version '8.7.3' apply false }\n", encoding="utf-8")
    (root / "gradle.properties").write_text("""org.gradle.jvmargs=-Xmx1536m -Dfile.encoding=UTF-8
org.gradle.daemon=false
org.gradle.parallel=false
android.useAndroidX=true
android.builder.sdkDownload=false
""", encoding="utf-8")
    (root / "app/build.gradle").write_text(f"""plugins {{ id 'com.android.application' }}
android {{
    namespace 'com.siraaj.webapk'
    compileSdk 35
    defaultConfig {{
        applicationId '{package_id}'
        minSdk 23
        targetSdk 35
        versionCode 1
        versionName '1.0'
    }}
}}
""", encoding="utf-8")
    label = html.escape(safe_name, quote=False)
    (root / "app/src/main/res/values/strings.xml").write_text(f"<resources><string name=\"app_name\">{label}</string></resources>\n", encoding="utf-8")
    (root / "app/src/main/res/values/styles.xml").write_text("""<resources>
  <style name="AppTheme" parent="android:style/Theme.Material.Light.NoActionBar">
    <item name="android:fontFamily">sans</item>
    <item name="android:colorAccent">#7657E8</item>
    <item name="android:statusBarColor">#10111B</item>
    <item name="android:navigationBarColor">#10111B</item>
    <item name="android:windowLightStatusBar">false</item>
  </style>
</resources>
""", encoding="utf-8")
    (root / "app/src/main/AndroidManifest.xml").write_text("""<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <uses-permission android:name="android.permission.INTERNET" />
  <application android:allowBackup="false" android:label="@string/app_name" android:theme="@style/AppTheme" android:usesCleartextTraffic="false">
    <activity android:name=".MainActivity" android:configChanges="orientation|screenSize|keyboardHidden" android:exported="true">
      <intent-filter><action android:name="android.intent.action.MAIN" /><category android:name="android.intent.category.LAUNCHER" /></intent-filter>
    </activity>
  </application>
</manifest>
""", encoding="utf-8")
    java_url = json.dumps(site_url, ensure_ascii=True)
    (root / "app/src/main/java/com/siraaj/webapk/MainActivity.java").write_text(f"""package com.siraaj.webapk;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public final class MainActivity extends Activity {{
  private static final String TARGET_URL = {java_url};
  private WebView webView;
  @Override public void onCreate(Bundle state) {{
    super.onCreate(state);
    getWindow().setStatusBarColor(Color.rgb(16, 17, 27));
    getWindow().setNavigationBarColor(Color.rgb(16, 17, 27));
    webView = new WebView(this);
    WebSettings settings = webView.getSettings();
    settings.setJavaScriptEnabled(true);
    settings.setDomStorageEnabled(true);
    settings.setAllowFileAccess(false);
    settings.setAllowContentAccess(false);
    settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
    webView.setWebViewClient(new WebViewClient() {{
      @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {{
        return handleUrl(request.getUrl());
      }}
      @Override public boolean shouldOverrideUrlLoading(WebView view, String url) {{
        return handleUrl(Uri.parse(url));
      }}
    }});
    setContentView(webView);
    webView.loadUrl(TARGET_URL);
  }}
  private boolean handleUrl(Uri uri) {{
    String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase();
    if ("https".equals(scheme) || "http".equals(scheme)) return false;
    if ("mailto".equals(scheme) || "tel".equals(scheme)) {{
      try {{ startActivity(new Intent(Intent.ACTION_VIEW, uri)); }} catch (Exception ignored) {{}}
    }}
    return true;
  }}
  @Override public void onBackPressed() {{
    if (webView != null && webView.canGoBack()) webView.goBack(); else super.onBackPressed();
  }}
}}
""", encoding="utf-8")
    (root / "gradle/wrapper").mkdir(parents=True, exist_ok=True)
    shutil.copy2(wrapper_root / "gradlew", root / "gradlew")
    shutil.copy2(wrapper_root / "gradle/wrapper/gradle-wrapper.jar", root / "gradle/wrapper/gradle-wrapper.jar")
    (root / "gradle/wrapper/gradle-wrapper.properties").write_text("""distributionBase=GRADLE_USER_HOME
distributionPath=wrapper/dists
distributionUrl=https\\://services.gradle.org/distributions/gradle-8.9-bin.zip
networkTimeout=10000
validateDistributionUrl=true
zipStoreBase=GRADLE_USER_HOME
zipStorePath=wrapper/dists
""", encoding="utf-8")
    os.chmod(root / "gradlew", 0o755)
