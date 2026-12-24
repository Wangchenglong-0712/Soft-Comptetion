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
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.unit.Dp

/**
 * 望航品牌标：航迹飞机 + 雷达环（与 Web/PWA 图标 frontend/public/icon.svg 一致）。
 * 白色客机从蓝色圆角底上斜向爬升，外圈青色弧线表示持续盯守。
 */
@Composable
fun WwBrandMark(size: Dp) {
    Canvas(modifier = Modifier.size(size)) {
        val s = this.size.minDimension
        fun px(v: Float) = v * s / 512f
        val center = Offset(px(256f), px(256f))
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

        // 外圈航程雷达环与青色盯守弧
        drawCircle(
            color = Color.White.copy(alpha = 0.22f),
            radius = px(162f),
            center = center,
            style = Stroke(px(14f))
        )
        val arcRadius = px(166f)
        drawArc(
            color = Color(0xFF62D5FF).copy(alpha = 0.8f),
            startAngle = 201.9f,
            sweepAngle = 104.7f,
            useCenter = false,
            topLeft = Offset(center.x - arcRadius, center.y - arcRadius),
            size = Size(arcRadius * 2f, arcRadius * 2f),
            style = Stroke(width = px(16f), cap = StrokeCap.Round)
        )

        // 斜向爬升的白色客机
        rotate(degrees = 42f, pivot = center) {
            val plane = Path().apply {
                moveTo(px(256f), px(118f))
                cubicTo(px(272f), px(118f), px(282f), px(148f), px(284f), px(192f))
                lineTo(px(284f), px(234f))
                lineTo(px(408f), px(320f))
                cubicTo(px(414f), px(325f), px(414f), px(338f), px(406f), px(342f))
                lineTo(px(288f), px(302f))
                lineTo(px(284f), px(352f))
                lineTo(px(330f), px(384f))
                cubicTo(px(336f), px(388f), px(334f), px(400f), px(326f), px(402f))
                lineTo(px(256f), px(382f))
                lineTo(px(186f), px(402f))
                cubicTo(px(178f), px(400f), px(176f), px(388f), px(182f), px(384f))
                lineTo(px(228f), px(352f))
                lineTo(px(224f), px(302f))
                lineTo(px(106f), px(342f))
                cubicTo(px(98f), px(338f), px(98f), px(325f), px(104f), px(320f))
                lineTo(px(228f), px(234f))
                lineTo(px(228f), px(192f))
                cubicTo(px(230f), px(148f), px(240f), px(118f), px(256f), px(118f))
                close()
            }
            drawPath(plane, Color.White)
        }
    }
}
