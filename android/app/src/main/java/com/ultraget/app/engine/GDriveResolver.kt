package com.ultraget.app.engine

import android.net.Uri

object GDriveResolver {
    private val FILE_ID_PATTERNS = listOf(
        Regex("/file/d/([a-zA-Z0-9_-]+)"),
        Regex("/uc\\?.*?\\bid=([a-zA-Z0-9_-]+)"),
        Regex("/open\\?.*?\\bid=([a-zA-Z0-9_-]+)")
    )

    fun extractFileId(url: String): String? {
        val uri = Uri.parse(url.trim())
        val host = uri.host?.lowercase() ?: return null
        if (host !in setOf("drive.google.com", "docs.google.com", "drive.usercontent.google.com")) {
            return null
        }
        uri.getQueryParameter("id")?.takeIf { it.isNotBlank() }?.let { return it }
        for (pat in FILE_ID_PATTERNS) {
            pat.find(url)?.groupValues?.getOrNull(1)?.let { return it }
        }
        return null
    }

    fun resolveDirectUrl(url: String): String? {
        val id = extractFileId(url) ?: return null
        return "https://drive.usercontent.google.com/download?id=$id&export=download&confirm=t"
    }
}
