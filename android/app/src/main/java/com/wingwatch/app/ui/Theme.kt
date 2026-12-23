package com.wingwatch.app.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

val WwPrimary = Color(0xFF2F6DF6)
val WwPrimaryDark = Color(0xFF2456C7)
val WwPageBg = Color(0xFFF4F5F7)
val WwTextPrimary = Color(0xFF0F172A)
val WwTextSecondary = Color(0xFF475569)
val WwTextMuted = Color(0xFF64748B)
val WwBorder = Color(0xFFE2E8F0)
val WwSuccess = Color(0xFF16A34A)
val WwWarning = Color(0xFFB45309)
val WwDanger = Color(0xFFDC2626)

private val LightColors = lightColorScheme(
    primary = WwPrimary,
    onPrimary = Color.White,
    primaryContainer = Color(0xFFE3ECFF),
    onPrimaryContainer = Color(0xFF0B2A6B),
    secondary = WwTextSecondary,
    onSecondary = Color.White,
    background = WwPageBg,
    onBackground = WwTextPrimary,
    surface = Color.White,
    onSurface = WwTextPrimary,
    surfaceVariant = Color(0xFFF1F5F9),
    onSurfaceVariant = WwTextSecondary,
    outline = Color(0xFFCBD5E1),
    error = WwDanger,
    onError = Color.White
)

@Composable
fun WingWatchTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = LightColors,
        content = content
    )
}
