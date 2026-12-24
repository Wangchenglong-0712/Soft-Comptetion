package com.wingwatch.app.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

// 与 Web 用户端 `frontend/src/styles.css` 的 CSS 变量保持一致（以 Web 为主）
val WwPrimary = Color(0xFF2F6DF6)
val WwPrimaryDark = Color(0xFF245BD8)
val WwPrimarySoft = Color(0xFFEAF1FF)
val WwPageBg = Color(0xFFF4F5F7)
val WwBackgroundSoft = Color(0xFFEEF0F3)
val WwTextPrimary = Color(0xFF1B2430)
val WwTextSecondary = Color(0xFF5B6675)
val WwTextMuted = Color(0xFF8B95A3)
val WwBorder = Color(0xFFE6E8EC)
val WwSuccess = Color(0xFF14A06B)
val WwSuccessSoft = Color(0xFFE4F6EE)
val WwWarning = Color(0xFFC97A06)
val WwWarningSoft = Color(0xFFFDF1DC)
val WwDanger = Color(0xFFDC2626)
val WwDangerSoft = Color(0xFFFDECEC)

private val LightColors = lightColorScheme(
    primary = WwPrimary,
    onPrimary = Color.White,
    primaryContainer = WwPrimarySoft,
    onPrimaryContainer = WwPrimaryDark,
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
