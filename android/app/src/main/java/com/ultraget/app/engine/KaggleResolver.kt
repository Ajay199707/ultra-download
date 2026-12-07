package com.ultraget.app.engine

import android.content.Context
import android.util.Base64
import java.net.URI

object KaggleResolver {
    private const val PREFS_NAME = "ultraget_kaggle"
    private const val KEY_USER = "username"
    private const val KEY_API = "api_key"

    private val datasetRegex = Regex("^/datasets/([^/]+)/([^/]+)")

    fun parseDatasetUrl(url: String): Pair<String, String>? {
        return try {
            val uri = URI(url.trim())
            val host = uri.host?.lowercase() ?: return null
            if (host != "kaggle.com" && host != "www.kaggle.com") return null
            val match = datasetRegex.find(uri.path ?: "") ?: return null
            match.groupValues[1] to match.groupValues[2]
        } catch (_: Exception) {
            null
        }
    }

    fun loadCredentials(context: Context): Pair<String, String>? {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val user = prefs.getString(KEY_USER, null)?.trim().orEmpty()
        val key = prefs.getString(KEY_API, null)?.trim().orEmpty()
        return if (user.isNotEmpty() && key.isNotEmpty()) user to key else null
    }

    fun saveCredentials(context: Context, username: String, apiKey: String) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_USER, username.trim())
            .putString(KEY_API, apiKey.trim())
            .apply()
    }

    fun resolve(context: Context, url: String): Triple<String, String, Map<String, String>>? {
        val (owner, slug) = parseDatasetUrl(url) ?: return null
        val (user, key) = loadCredentials(context)
            ?: error("Kaggle API credentials not set.")
        val raw = "$user:$key".toByteArray(Charsets.UTF_8)
        val token = Base64.encodeToString(raw, Base64.NO_WRAP)
        val apiUrl = "https://www.kaggle.com/api/v1/datasets/download/$owner/$slug"
        return Triple(apiUrl, "$slug.zip", mapOf("Authorization" to "Basic $token"))
    }
}
