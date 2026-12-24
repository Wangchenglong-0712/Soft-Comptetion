package com.wingwatch.app.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.unit.Dp

/**
 * 望航品牌标：翼眼雷达（与 Web/PWA 图标 frontend/public/icon.svg 一致）。
 * 眼形双翼 + 青色雷达虹膜，表达「盯守价格、注视航程」。
 */
@Composable
fun WwBrandMark(size: Dp) {
    Canvas(modifier = Modifier.size(size)) {
        val s = this.size.minDimension
        fun px(v: Float) = v * s / 512f
        val corner = CornerRadius(px(112f), px(112f))

        drawRoundRect(
            brush = Brush.linearGradient(
                colors = listOf(Color(0xFF0A1E52), Color(0xFF2B66F0), Color(0xFF5EA4FF)),
                start = Offset(px(90f), px(40f)),
                end = Offset(px(430f), px(480f))
            ),
            size = Size(s, s),
            cornerRadius = corner
        )
        drawRoundRect(
            brush = Brush.radialGradient(
                colors = listOf(Color.White.copy(alpha = 0.25f), Color.Transparent),
                center = Offset(px(112f), px(82f)),
                radius = px(420f)
            ),
            size = Size(s, s),
            cornerRadius = corner
        )

        rotate(degrees = -6f, pivot = Offset(px(256f), px(256f))) {
            val eye = Stroke(width = px(44f), cap = StrokeCap.Round, join = StrokeJoin.Round)
            val upper = Path().apply {
                moveTo(px(100f), px(286f))
                cubicTo(px(176f), px(184f), px(296f), px(146f), px(414f), px(202f))
            }
            val lower = Path().apply {
                moveTo(px(100f), px(286f))
                cubicTo(px(194f), px(362f), px(314f), px(360f), px(414f), px(202f))
            }
            drawPath(upper, Color.White, style = eye)
            drawPath(lower, Color.White, style = eye)

            val iris = Offset(px(270f), px(264f))
            drawCircle(Color(0xFF62D5FF), radius = px(62f), center = iris)
            drawCircle(
                Color.White.copy(alpha = 0.5f),
                radius = px(62f),
                center = iris,
                style = Stroke(px(6f))
            )
            drawCircle(
                Color.White.copy(alpha = 0.55f),
                radius = px(42f),
                center = iris,
                style = Stroke(px(5f))
            )
            drawCircle(Color(0xFF0A1E52), radius = px(24f), center = iris)
            drawCircle(
                Color.White.copy(alpha = 0.95f),
                radius = px(9f),
                center = Offset(px(290f), px(242f))
            )
        }
    }
}
