interface KVNamespace {
  get(key: string, type: "text"): Promise<string | null>;
  get(key: string, type: "arrayBuffer"): Promise<ArrayBuffer | null>;
  put(key: string, value: string | ArrayBuffer, options?: { expirationTtl?: number }): Promise<void>;
  delete(key: string): Promise<void>;
}

export interface Env {
  SIRAAJ_FILES: KVNamespace;
  ASSETS?: { fetch(request: Request): Promise<Response> };
  ACCESS_CODE?: string;
  RUNNER_TOKEN?: string;
  GITHUB_TOKEN?: string;
  GITHUB_REPOSITORY?: string;
  GITHUB_WORKFLOW?: string;
  GITHUB_REF?: string;
  ALLOWED_ORIGIN?: string;
}

type Job = {
  id: string;
  status: "queued" | "building" | "done" | "error";
  siteUrl?: string;
  appName: string;
  packageId: string;
  createdAt: number;
  message: string;
};

const TTL_SECONDS = 30 * 60;
const MAX_APK_BYTES = 20 * 1024 * 1024;
const MAX_REQUEST_BYTES = 8192;
const DAILY_BUILD_LIMIT = 25;
const ID_RE = /^[a-f0-9]{32}$/;
const PACKAGE_RE = /^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$/;

function json(data: unknown, status = 200, headers: HeadersInit = {}): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...headers },
  });
}

async function digest(value: string): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)));
}

async function safeEqual(actual: string, expected: string | undefined): Promise<boolean> {
  if (!expected) return false;
  const [a, b] = await Promise.all([digest(actual), digest(expected)]);
  let mismatch = 0;
  for (let i = 0; i < a.length; i++) mismatch |= a[i] ^ b[i];
  return mismatch === 0;
}

function bearer(request: Request): string {
  const value = request.headers.get("authorization") || "";
  return value.startsWith("Bearer ") ? value.slice(7) : "";
}

function originAllowed(request: Request, env: Env): boolean {
  const expected = env.ALLOWED_ORIGIN?.replace(/\/$/, "");
  const actual = request.headers.get("origin")?.replace(/\/$/, "");
  if (!expected) return false;
  if (actual) return actual === expected;
  try { return new URL(request.url).origin === expected; } catch { return false; }
}

function corsHeaders(request: Request, env: Env): HeadersInit {
  if (!originAllowed(request, env)) return {};
  return {
    "access-control-allow-origin": env.ALLOWED_ORIGIN!,
    "access-control-allow-methods": "GET, POST, OPTIONS",
    "access-control-allow-headers": "Authorization, Content-Type",
    "access-control-max-age": "600",
    vary: "Origin",
  };
}

function normalizeSiteUrl(raw: unknown): string | null {
  if (typeof raw !== "string" || raw.trim().length === 0 || raw.length > 2048 || raw.includes("\\") || /[\u0000-\u001f\u007f]/.test(raw)) return null;
  let parsed: URL;
  try { parsed = new URL(raw.trim()); } catch { return null; }
  if (parsed.protocol !== "https:" || parsed.username || parsed.password) return null;
  const host = parsed.hostname.toLowerCase().replace(/\.$/, "");
  if (!host || !host.includes(".") || host.includes(":")) return null;
  if (/^(?:\d{1,3}\.){3}\d{1,3}$/.test(host)) return null;
  if (host === "localhost" || [".localhost", ".local", ".internal", ".test"].some(suffix => host.endsWith(suffix))) return null;
  const labels = host.split(".");
  if (labels.some(label => !label || label.length > 63 || !/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(label))) return null;
  if (!/[a-z]/i.test(labels[labels.length - 1])) return null;
  if (parsed.port && (Number(parsed.port) < 1 || Number(parsed.port) > 65535)) return null;
  return parsed.href;
}

function safeName(raw: unknown): string {
  const source = typeof raw === "string" ? raw : "";
  const cleaned = [...source.normalize("NFC")].filter(c => /[\p{L}\p{N} ._-]/u.test(c)).join("").replace(/\s+/g, " ").trim().replace(/^[ ._-]+|[ ._-]+$/g, "").slice(0, 42);
  return cleaned || "تطبيقي";
}

function safePackage(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const value = raw.trim();
  return value.length <= 150 && PACKAGE_RE.test(value) ? value : null;
}

function idFromPath(path: string, suffix: string): string | null {
  const m = path.match(new RegExp(`^/runner/jobs/([a-f0-9]{32})/${suffix}$`));
  return m?.[1] || null;
}

function setupReady(env: Env): boolean {
  return !!(env.SIRAAJ_FILES && env.ACCESS_CODE && env.RUNNER_TOKEN && env.GITHUB_TOKEN &&
    env.GITHUB_REPOSITORY && env.GITHUB_WORKFLOW && env.GITHUB_REF && env.ALLOWED_ORIGIN);
}

function dispatchConfigValid(env: Env): boolean {
  const repo = env.GITHUB_REPOSITORY || "";
  const workflow = env.GITHUB_WORKFLOW || "";
  const ref = env.GITHUB_REF || "";
  const origin = env.ALLOWED_ORIGIN || "";
  try {
    const parsed = new URL(origin);
    if (parsed.protocol !== "https:" || parsed.origin !== origin.replace(/\/$/, "") || !["", "/"].includes(parsed.pathname) || parsed.search || parsed.hash) return false;
  } catch { return false; }
  return /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo) &&
    /^[A-Za-z0-9_.-]+\.(?:yml|yaml)$/.test(workflow) &&
    /^[A-Za-z0-9][A-Za-z0-9._/-]{0,254}$/.test(ref) && !ref.includes("..");
}

async function smallJson(request: Request): Promise<Record<string, unknown> | null> {
  const lengthText = request.headers.get("content-length") || "";
  if (lengthText && (!/^\d+$/.test(lengthText) || Number(lengthText) > MAX_REQUEST_BYTES)) return null;
  const text = await request.text();
  if (new TextEncoder().encode(text).byteLength > MAX_REQUEST_BYTES) return null;
  try {
    const value: unknown = JSON.parse(text);
    return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
  } catch { return null; }
}

async function readJob(env: Env, id: string): Promise<Job | null> {
  const value = await env.SIRAAJ_FILES.get(`job:${id}`, "text");
  if (!value) return null;
  try { return JSON.parse(value) as Job; } catch { return null; }
}

async function writeJob(env: Env, job: Job): Promise<void> {
  await env.SIRAAJ_FILES.put(`job:${job.id}`, JSON.stringify(job), { expirationTtl: TTL_SECONDS });
}

async function ownerAuth(request: Request, env: Env): Promise<boolean> {
  return originAllowed(request, env) && await safeEqual(bearer(request), env.ACCESS_CODE);
}

async function runnerAuth(request: Request, env: Env): Promise<boolean> {
  return await safeEqual(bearer(request), env.RUNNER_TOKEN);
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const path = url.pathname;
    const cors = corsHeaders(request, env);

    // Serve the static site from this same Worker origin; only API routes execute backend logic.
    if (!path.startsWith("/api/") && !path.startsWith("/runner/")) {
      if (env.ASSETS) return env.ASSETS.fetch(request);
      return json({ error: "not_found" }, 404);
    }

    if (request.method === "OPTIONS" && path.startsWith("/api/")) {
      if (!originAllowed(request, env)) return json({ error: "forbidden" }, 403);
      return new Response(null, { status: 204, headers: cors });
    }
    if (!setupReady(env)) return json({ error: "service_unavailable", message: "خدمة البناء غير مهيأة بالكامل." }, 503, cors);

    if (path === "/api/build" && request.method === "POST") {
      if (!await ownerAuth(request, env)) return json({ error: "unauthorized", message: "رمز الوصول غير صحيح." }, 401, cors);
      if (!dispatchConfigValid(env)) return json({ error: "configuration_error", message: "إعداد الخدمة غير صالح." }, 503, cors);
      const body = await smallJson(request);
      if (!body) return json({ error: "invalid_request", message: "بيانات الطلب غير صالحة." }, 400, cors);
      const siteUrl = normalizeSiteUrl(body.siteUrl);
      const packageId = safePackage(body.packageId);
      if (!siteUrl) return json({ error: "invalid_url", message: "أدخل رابط HTTPS صالحًا لموقع عام." }, 400, cors);
      if (!packageId) return json({ error: "invalid_package", message: "معرّف الحزمة غير صالح." }, 400, cors);
      const appName = safeName(body.appName);

      const day = new Date().toISOString().slice(0, 10);
      const counterKey = `daily:${day}`;
      const current = Number(await env.SIRAAJ_FILES.get(counterKey, "text") || "0");
      if (!Number.isFinite(current) || current >= DAILY_BUILD_LIMIT) return json({ error: "daily_limit", message: "تم بلوغ حد البناء اليومي التقريبي؛ قد يتأثر العدّاد بتأخر KV أو الطلبات المتزامنة." }, 429, cors);
      // Best-effort prototype counter only: KV reads/writes are eventually consistent and concurrent increments can race.
      // This is not an enforceable quota, billing control, or guarantee that the daily limit cannot be exceeded.
      await env.SIRAAJ_FILES.put(counterKey, String(current + 1), { expirationTtl: 48 * 60 * 60 });

      const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
      const job: Job = { id, status: "queued", siteUrl, appName, packageId, createdAt: Date.now(), message: "استُلم الطلب؛ البناء في قائمة الانتظار." };
      try { await writeJob(env, job); }
      catch { return json({ error: "storage_unavailable", message: "تعذّر حفظ بيانات البناء مؤقتًا." }, 503, cors); }

      const [owner, repo] = env.GITHUB_REPOSITORY!.split("/");
      if (!owner || !repo || env.GITHUB_REPOSITORY!.split("/").length !== 2) {
        await env.SIRAAJ_FILES.delete(`job:${id}`).catch(() => undefined);
        return json({ error: "configuration_error", message: "إعداد المستودع غير صالح." }, 503, cors);
      }
      try {
        const response = await fetch(`https://api.github.com/repos/${owner}/${repo}/actions/workflows/${encodeURIComponent(env.GITHUB_WORKFLOW!)}/dispatches`, {
          method: "POST",
          headers: { authorization: `Bearer ${env.GITHUB_TOKEN}`, accept: "application/vnd.github+json", "x-github-api-version": "2022-11-28", "content-type": "application/json", "user-agent": "siraaj-worker" },
          body: JSON.stringify({ ref: env.GITHUB_REF, inputs: { build_id: id } }),
        });
        if (response.status !== 204) throw new Error("dispatch_failed");
      } catch {
        await env.SIRAAJ_FILES.delete(`job:${id}`).catch(() => undefined);
        return json({ error: "dispatch_failed", message: "تعذّر بدء البناء. بيانات الموقع لم تُرسل إلى مدخلات GitHub." }, 502, cors);
      }
      return json({ jobId: id, status: "queued", message: job.message }, 202, cors);
    }

    const ownerJob = path.match(/^\/api\/jobs\/([a-f0-9]{32})$/);
    if (ownerJob && request.method === "GET") {
      if (!await ownerAuth(request, env)) return json({ error: "unauthorized", message: "رمز الوصول غير صحيح." }, 401, cors);
      const job = await readJob(env, ownerJob[1]);
      if (!job) return json({ error: "not_found" }, 404, cors);
      return json({ status: job.status, message: job.message, ...(job.status === "done" ? { downloadUrl: `/api/download/${job.id}` } : {}) }, 200, cors);
    }

    const download = path.match(/^\/api\/download\/([a-f0-9]{32})$/);
    if (download && request.method === "GET") {
      if (!await ownerAuth(request, env)) return json({ error: "unauthorized", message: "رمز الوصول غير صحيح." }, 401, cors);
      const job = await readJob(env, download[1]);
      if (!job || job.status !== "done") return json({ error: "not_found" }, 404, cors);
      const apk = await env.SIRAAJ_FILES.get(`apk:${job.id}`, "arrayBuffer");
      if (!apk) return json({ error: "not_found" }, 404, cors);
      return new Response(apk, { status: 200, headers: { ...cors, "content-type": "application/vnd.android.package-archive", "content-length": String(apk.byteLength), "content-disposition": 'attachment; filename="siraaj-app.apk"', "cache-control": "no-store" } });
    }

    if (path === "/runner/jobs/start" && request.method === "POST") {
      if (!await runnerAuth(request, env)) return json({ error: "unauthorized" }, 401);
      const body = await smallJson(request);
      const id = typeof body?.build_id === "string" ? body.build_id : "";
      if (!ID_RE.test(id)) return json({ error: "invalid_id" }, 400);
      const job = await readJob(env, id);
      if (!job || job.status !== "queued") return json({ error: "job_unavailable" }, 404);
      job.status = "building";
      job.message = "جارٍ بناء التطبيق على runner مؤقت.";
      await writeJob(env, job);
      return json({ ok: true });
    }

    const configId = idFromPath(path, "config");
    if (configId && request.method === "GET") {
      if (!await runnerAuth(request, env)) return json({ error: "unauthorized" }, 401);
      const job = await readJob(env, configId);
      if (!job || job.status !== "building" || !job.siteUrl) return json({ error: "job_unavailable" }, 404);
      return json({ site_url: job.siteUrl, app_name: job.appName, package_id: job.packageId }, 200, { "cache-control": "no-store" });
    }

    const completeId = idFromPath(path, "complete");
    if (completeId && request.method === "POST") {
      if (!await runnerAuth(request, env)) return json({ error: "unauthorized" }, 401);
      const job = await readJob(env, completeId);
      if (!job || job.status !== "building") return json({ error: "job_unavailable" }, 404);
      const length = Number(request.headers.get("content-length") || "0");
      if (!length || length > MAX_APK_BYTES) return json({ error: "too_large" }, 413);
      const apk = await request.arrayBuffer();
      if (apk.byteLength < 10_000 || apk.byteLength > MAX_APK_BYTES || apk.byteLength !== length) return json({ error: "invalid_apk" }, 400);
      const sig = new Uint8Array(apk, 0, 4);
      if (sig[0] !== 0x50 || sig[1] !== 0x4b) return json({ error: "invalid_apk" }, 400);
      await env.SIRAAJ_FILES.put(`apk:${completeId}`, apk, { expirationTtl: TTL_SECONDS });
      job.siteUrl = undefined;
      job.status = "done";
      job.message = "اكتمل إنشاء APK تجريبي.";
      await writeJob(env, job);
      return json({ ok: true });
    }

    const failId = idFromPath(path, "fail");
    if (failId && request.method === "POST") {
      if (!await runnerAuth(request, env)) return json({ error: "unauthorized" }, 401);
      const job = await readJob(env, failId);
      if (!job || job.status !== "building") return json({ error: "job_unavailable" }, 404);
      job.siteUrl = undefined;
      job.status = "error";
      job.message = "تعذّر البناء. تحقق من عنوان HTTPS وإعدادات خدمة البناء.";
      await writeJob(env, job);
      return json({ ok: true });
    }

    return json({ error: "not_found" }, 404, path.startsWith("/api/") ? cors : {});
  },
};
