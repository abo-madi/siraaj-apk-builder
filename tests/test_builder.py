from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
from builder import InvalidProject, normalize_site_url, safe_app_name, validate_package_id, write_android_project


class SiteUrlTests(unittest.TestCase):
    def test_accepts_and_normalizes_public_https_url(self):
        self.assertEqual(normalize_site_url(" https://Example.com/path?q=1 "), "https://example.com/path?q=1")

    def test_rejects_http_local_private_literal_and_credentials(self):
        for url in (
            "http://example.com", "https://localhost", "https://thing.local/", "https://router.internal/",
            "https://127.0.0.1", "https://192.168.1.1", "https://user:pass@example.com/", "not a url",
        ):
            with self.subTest(url=url), self.assertRaises(InvalidProject):
                normalize_site_url(url)

    def test_rejects_malformed_hosts_and_oversized_url(self):
        for url in ("https://-bad.example/", "https://bad_.example/", "https://example.com/" + "a" * 2050):
            with self.subTest(url=url), self.assertRaises(InvalidProject):
                normalize_site_url(url)

    def test_package_validation_and_name_sanitization(self):
        self.assertEqual(validate_package_id("com.example.app_2"), "com.example.app_2")
        for package_id in ("com", "com..example", "1com.example", "com.example;evil"):
            with self.subTest(package_id=package_id), self.assertRaises(InvalidProject):
                validate_package_id(package_id)
        self.assertEqual(safe_app_name("  سِراج <>\n تطبيق  "), "سِراج تطبيق")


class AndroidWrapperTests(unittest.TestCase):
    def test_generated_wrapper_opens_url_inside_webview(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            project = base / "project"
            project.mkdir()
            write_android_project(project, "تجربة", "com.example.safe", "https://example.com/path", ROOT / "builder")
            gradle = (project / "app/build.gradle").read_text()
            self.assertIn("minSdk 23", gradle)
            self.assertIn("targetSdk 35", gradle)
            self.assertTrue((project / "gradlew").is_file())
            source = (project / "app/src/main/java/com/siraaj/webapk/MainActivity.java").read_text()
            self.assertIn("https://example.com/path", source)
            self.assertIn("webView.loadUrl(TARGET_URL)", source)
            self.assertIn("MIXED_CONTENT_NEVER_ALLOW", source)
            manifest = (project / "app/src/main/AndroidManifest.xml").read_text()
            self.assertIn("android.permission.INTERNET", manifest)
            self.assertIn('usesCleartextTraffic=\"false\"', manifest)

    def test_site_url_is_not_interpolated_as_executable_source(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            project = base / "project"
            project.mkdir()
            write_android_project(project, "تجربة", "com.example.safe", "https://example.com/%22%3Btest", ROOT / "builder")
            source = (project / "app/src/main/java/com/siraaj/webapk/MainActivity.java").read_text()
            self.assertIn("https://example.com/%22%3Btest", source)
            self.assertIn('private static final String TARGET_URL = "https://example.com/%22%3Btest";', source)

    def test_workflow_has_only_random_id_input_and_never_uploads_artifacts(self):
        workflow = (ROOT / ".github/workflows/build-siraaj.yml").read_text()
        runner = (ROOT / ".github/scripts/runner.py").read_text()
        builder = (ROOT / ".github/scripts/builder.py").read_text()
        self.assertIn("build_id:", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("upload-artifact", workflow)
        for content in (workflow, runner, builder):
            self.assertNotIn("sdkmanager", content.lower())
            self.assertNotIn("licenses --accept", content.lower())
            self.assertNotIn("--licenses --accept", content.lower())
        self.assertIn("test -f \"$SDK/platforms/android-35/android.jar\"", workflow)
        self.assertIn("preinstalled_android_sdk_missing", runner)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("siteUrl:", workflow)
        self.assertNotIn("appName:", workflow)
        self.assertNotIn("packageId:", workflow)
        self.assertIn("        env:\n          SIRAAJ_WORKER_URL: ${{ secrets.SIRAAJ_WORKER_URL }}", workflow)
        self.assertNotIn("    env:\n      SIRAAJ_WORKER_URL:", workflow)

    def test_generated_gradle_template_never_installs_android_sdk_or_accepts_licenses(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp) / "project"
            project.mkdir()
            write_android_project(project, "تجربة", "com.example.safe", "https://example.com", ROOT / "builder")
            gradle_files = [project / "settings.gradle", project / "build.gradle", project / "app/build.gradle", project / "gradle.properties", project / "gradle/wrapper/gradle-wrapper.properties"]
            for path in gradle_files:
                content = path.read_text().lower()
                self.assertNotIn("sdkmanager", content)
                self.assertNotIn("licenses --accept", content)
            self.assertIn("android.builder.sdkDownload=false", (project / "gradle.properties").read_text())

    def test_ui_retries_missing_kv_reads_and_published_copy_matches(self):
        source = (ROOT / "index.html").read_text()
        published = (ROOT / "public/index.html").read_text()
        self.assertEqual(source, published)
        self.assertIn("if(response.status===404)return null", source)
        self.assertIn("let observedBuilding=false", source)
        self.assertIn("attempt<22", source)

    def test_daily_kv_counter_is_documented_as_approximate_not_a_quota_guarantee(self):
        worker = (ROOT / "worker/src/index.ts").read_text()
        self.assertIn("not an enforceable quota, billing control, or guarantee", worker)
        self.assertIn("قد يتأثر العدّاد بتأخر KV أو الطلبات المتزامنة", worker)


if __name__ == "__main__":
    unittest.main(verbosity=2)
