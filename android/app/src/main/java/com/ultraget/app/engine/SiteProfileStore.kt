package com.ultraget.app.engine

import android.content.Context
import android.net.Uri
import org.json.JSONObject

object SiteProfileStore {
    private const val PREFS = "ultraget_prefs"
    private const val KEY_PROFILES = "site_profiles_json"
    private const val KEY_AUTO_CAT = "auto_categorize"
    private const val KEY_DAY_SPEED_KBPS = "day_speed_kbps"

    private val CATEGORY_EXTS = mapOf(
        "Videos" to setOf("mp4", "mkv", "avi", "mov", "webm", "flv", "m4v", "ts"),
        "Audio" to setOf("mp3", "flac", "wav", "aac", "ogg", "m4a", "opus"),
        "Archives" to setOf("zip", "7z", "rar", "tar", "gz", "bz2", "xz"),
        "Documents" to setOf("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv"),
        "Programs" to setOf("apk", "exe", "msi", "deb", "dmg"),
        "Images" to setOf("png", "jpg", "jpeg", "gif", "webp", "svg")
    )

    fun categorizeFilename(filename: String): String? {
        val ext = filename.substringAfterLast('.', "").lowercase()
        if (ext.isBlank()) return null
        return CATEGORY_EXTS.entries.firstOrNull { ext in it.value }?.key
    }

    fun isAutoCategorize(ctx: Context): Boolean =
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_AUTO_CAT, false)

    fun setAutoCategorize(ctx: Context, enabled: Boolean) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(KEY_AUTO_CAT, enabled).apply()
    }

    fun getDaySpeedKbps(ctx: Context): Int =
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getInt(KEY_DAY_SPEED_KBPS, 0)

    fun setDaySpeedKbps(ctx: Context, kbps: Int) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putInt(KEY_DAY_SPEED_KBPS, kbps.coerceAtLeast(0)).apply()
    }

    fun saveDomainProfile(ctx: Context, domain: String, authHeader: String?, cookieHeader: String?) {
        val cleanDom = domain.trim().trimStart('.').lowercase()
        if (cleanDom.isBlank()) return
        val prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val root = try {
            JSONObject(prefs.getString(KEY_PROFILES, "{}") ?: "{}")
        } catch (_: Exception) {
            JSONObject()
        }
        val obj = root.optJSONObject(cleanDom) ?: JSONObject()
        if (!authHeader.isNullOrBlank()) obj.put("Authorization", authHeader.trim())
        if (!cookieHeader.isNullOrBlank()) obj.put("Cookie", cookieHeader.trim())
        root.put(cleanDom, obj)
        prefs.edit().putString(KEY_PROFILES, root.toString()).apply()
    }

    fun matchHeaders(ctx: Context, url: String): Map<String, String> {
        val host = Uri.parse(url).host?.lowercase() ?: return emptyMap()
        val raw = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_PROFILES, "{}") ?: "{}"
        val root = try { JSONObject(raw) } catch (_: Exception) { return emptyMap() }
        val result = mutableMapOf<String, String>()
        val keys = root.keys().asSequence().toList().sortedBy { it.length }
        for (dom in keys) {
            if (host == dom || host.endsWith(".$dom")) {
                val obj = root.optJSONObject(dom) ?: continue
                for (h in obj.keys()) {
                    result[h] = obj.optString(h)
                }
            }
        }
        return result
    }
}
