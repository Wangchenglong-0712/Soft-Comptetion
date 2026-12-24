package com.wingwatch.app

import android.app.DatePickerDialog
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.wingwatch.app.ui.WwBackgroundSoft
import com.wingwatch.app.ui.WwBorder
import com.wingwatch.app.ui.WwDanger
import com.wingwatch.app.ui.WwDangerSoft
import com.wingwatch.app.ui.WwPageBg
import com.wingwatch.app.ui.WwPrimary
import com.wingwatch.app.ui.WwPrimaryDark
import com.wingwatch.app.ui.WwPrimarySoft
import com.wingwatch.app.ui.WwSuccess
import com.wingwatch.app.ui.WwSuccessSoft
import com.wingwatch.app.ui.WwTextMuted
import com.wingwatch.app.ui.WwTextPrimary
import com.wingwatch.app.ui.WwTextSecondary
import com.wingwatch.app.ui.WwWarning
import com.wingwatch.app.ui.WwWarningSoft
import java.util.Calendar

internal enum class WwButtonKind { PRIMARY, GREEN, GHOST, DANGER, DANGER_OUTLINE }

@Composable
internal fun WwButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    kind: WwButtonKind = WwButtonKind.PRIMARY,
    small: Boolean = false,
    enabled: Boolean = true,
    height: Dp? = null
) {
    val shape = RoundedCornerShape(if (small) 10.dp else 12.dp)
    val padding = PaddingValues(horizontal = if (small) 12.dp else 16.dp, vertical = if (small) 7.dp else 10.dp)
    val buttonModifier = modifier
        .let { if (height != null) it.height(height) else it }
        .let { if (small) it.heightIn(min = 34.dp) else it.heightIn(min = 44.dp) }
    val textSize = if (small) 13.sp else 15.sp
    when (kind) {
        WwButtonKind.PRIMARY -> Button(
            onClick = onClick,
            enabled = enabled,
            modifier = buttonModifier,
            shape = shape,
            contentPadding = padding,
            colors = ButtonDefaults.buttonColors(containerColor = WwPrimary, contentColor = Color.White)
        ) { Text(text, fontSize = textSize, fontWeight = FontWeight.SemiBold, maxLines = 1) }
        WwButtonKind.GREEN -> Button(
            onClick = onClick,
            enabled = enabled,
            modifier = buttonModifier,
            shape = shape,
            contentPadding = padding,
            colors = ButtonDefaults.buttonColors(containerColor = WwSuccess, contentColor = Color.White)
        ) { Text(text, fontSize = textSize, fontWeight = FontWeight.SemiBold, maxLines = 1) }
        WwButtonKind.GHOST -> OutlinedButton(
            onClick = onClick,
            enabled = enabled,
            modifier = buttonModifier,
            shape = shape,
            contentPadding = padding,
            border = BorderStroke(1.dp, WwBorder),
            colors = ButtonDefaults.outlinedButtonColors(containerColor = Color.White, contentColor = WwTextSecondary)
        ) { Text(text, fontSize = textSize, fontWeight = FontWeight.SemiBold, maxLines = 1) }
        WwButtonKind.DANGER -> Button(
            onClick = onClick,
            enabled = enabled,
            modifier = buttonModifier,
            shape = shape,
            contentPadding = padding,
            colors = ButtonDefaults.buttonColors(containerColor = WwDanger, contentColor = Color.White)
        ) { Text(text, fontSize = textSize, fontWeight = FontWeight.SemiBold, maxLines = 1) }
        WwButtonKind.DANGER_OUTLINE -> OutlinedButton(
            onClick = onClick,
            enabled = enabled,
            modifier = buttonModifier,
            shape = shape,
            contentPadding = padding,
            border = BorderStroke(1.dp, Color(0xFFF3B5B5)),
            colors = ButtonDefaults.outlinedButtonColors(containerColor = Color.White, contentColor = WwDanger)
        ) { Text(text, fontSize = textSize, fontWeight = FontWeight.SemiBold, maxLines = 1) }
    }
}

@Composable
internal fun WwLinkButton(
    text: String,
    onClick: () -> Unit,
    enabled: Boolean = true,
    danger: Boolean = false,
    color: Color = if (danger) WwDanger else WwTextMuted,
    fontSize: androidx.compose.ui.unit.TextUnit = 13.sp
) {
    Text(
        text,
        fontSize = fontSize,
        color = if (enabled) color else color.copy(alpha = 0.45f),
        modifier = Modifier
            .clip(RoundedCornerShape(6.dp))
            .clickable(enabled = enabled, onClick = onClick)
            .padding(vertical = 2.dp)
    )
}

@Composable
internal fun WwBadge(text: String, tone: String = "", modifier: Modifier = Modifier) {
    val (bg, fg) = when (tone) {
        "blue" -> WwPrimarySoft to WwPrimaryDark
        "green" -> WwSuccessSoft to WwSuccess
        "amber" -> WwWarningSoft to WwWarning
        "red" -> WwDangerSoft to WwDanger
        else -> WwBackgroundSoft to WwTextSecondary
    }
    Surface(color = bg, shape = RoundedCornerShape(50), modifier = modifier) {
        Text(
            text,
            color = fg,
            fontSize = 11.5.sp,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
            maxLines = 1
        )
    }
}

@Composable
internal fun WwStatusBadge(status: String) {
    WwBadge(badgeLabel(status), badgeTone(status))
}

@Composable
internal fun WwCard(
    modifier: Modifier = Modifier,
    padding: Dp = 14.dp,
    background: Color = Color.White,
    border: Color? = null,
    content: @Composable ColumnScope.() -> Unit
) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        color = background,
        shadowElevation = 1.dp,
        border = border?.let { BorderStroke(1.dp, it) }
    ) {
        Column(modifier = Modifier.padding(padding), content = content)
    }
}

@Composable
internal fun WwSectionHeader(title: String, count: Int? = null) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(horizontal = 2.dp)) {
        Text(title, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
        if (count != null) {
            Spacer(Modifier.width(6.dp))
            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(50)) {
                Text(
                    count.toString(),
                    fontSize = 12.sp,
                    color = WwTextMuted,
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 1.dp)
                )
            }
        }
    }
}

@Composable
internal fun WwEmptyCard(text: String) {
    WwCard(padding = 26.dp) {
        Text(
            text,
            fontSize = 13.sp,
            color = WwTextMuted,
            textAlign = TextAlign.Center,
            lineHeight = 19.sp,
            modifier = Modifier.fillMaxWidth()
        )
    }
}

@Composable
internal fun WwField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    placeholder: String = "",
    singleLine: Boolean = true,
    minLines: Int = 1,
    keyboardType: KeyboardType = KeyboardType.Text,
    enabled: Boolean = true,
    hint: String? = null
) {
    Column(modifier = modifier) {
        if (label.isNotEmpty()) {
            Text(label, fontSize = 12.sp, color = WwTextSecondary, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(4.dp))
        }
        OutlinedTextField(
            value = value,
            onValueChange = onValueChange,
            modifier = Modifier.fillMaxWidth(),
            enabled = enabled,
            singleLine = singleLine,
            minLines = if (singleLine) 1 else minLines,
            placeholder = if (placeholder.isNotEmpty()) ({ Text(placeholder, fontSize = 13.sp, color = WwTextMuted) }) else null,
            keyboardOptions = KeyboardOptions(keyboardType = keyboardType),
            shape = RoundedCornerShape(10.dp),
            textStyle = androidx.compose.ui.text.TextStyle(fontSize = 14.sp, color = WwTextPrimary)
        )
        if (!hint.isNullOrEmpty()) {
            Spacer(Modifier.height(3.dp))
            Text(hint, fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp)
        }
    }
}

@Composable
internal fun WwCheckRow(
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    text: String,
    modifier: Modifier = Modifier
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .clickable { onCheckedChange(!checked) }
            .padding(vertical = 2.dp)
    ) {
        Checkbox(
            checked = checked,
            onCheckedChange = onCheckedChange,
            colors = CheckboxDefaults.colors(checkedColor = WwPrimary)
        )
        Text(text, fontSize = 13.sp, color = WwTextSecondary, lineHeight = 18.sp)
    }
}

@Composable
internal fun WwSelect(
    label: String,
    options: List<Pair<String, String>>,
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier
) {
    var expanded by remember { mutableStateOf(false) }
    val currentLabel = options.firstOrNull { it.first == value }?.second ?: value
    Column(modifier = modifier) {
        if (label.isNotEmpty()) {
            Text(label, fontSize = 12.sp, color = WwTextSecondary, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(4.dp))
        }
        Box {
            OutlinedButton(
                onClick = { expanded = true },
                modifier = Modifier.fillMaxWidth().height(48.dp),
                shape = RoundedCornerShape(10.dp),
                contentPadding = PaddingValues(horizontal = 12.dp),
                border = BorderStroke(1.dp, WwBorder),
                colors = ButtonDefaults.outlinedButtonColors(containerColor = Color.White, contentColor = WwTextPrimary)
            ) {
                Text(currentLabel.ifEmpty { "请选择" }, fontSize = 13.sp, modifier = Modifier.weight(1f), maxLines = 1)
                Text("▾", fontSize = 12.sp, color = WwTextMuted)
            }
            DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
                options.forEach { (v, l) ->
                    DropdownMenuItem(
                        text = {
                            Text(
                                l,
                                fontSize = 13.sp,
                                color = if (v == value) WwPrimary else WwTextPrimary,
                                fontWeight = if (v == value) FontWeight.SemiBold else FontWeight.Normal
                            )
                        },
                        onClick = {
                            expanded = false
                            onValueChange(v)
                        }
                    )
                }
            }
        }
    }
}

@Composable
internal fun WwDateField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true
) {
    val context = LocalContext.current
    Column(modifier = modifier) {
        if (label.isNotEmpty()) {
            Text(label, fontSize = 12.sp, color = WwTextSecondary, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(4.dp))
        }
        OutlinedButton(
            onClick = {
                if (!enabled) return@OutlinedButton
                val cal = Calendar.getInstance()
                val m = Regex("""^(\d{4})-(\d{2})-(\d{2})$""").find(value)
                if (m != null) {
                    cal.set(Calendar.YEAR, m.groupValues[1].toInt())
                    cal.set(Calendar.MONTH, m.groupValues[2].toInt() - 1)
                    cal.set(Calendar.DAY_OF_MONTH, m.groupValues[3].toInt())
                }
                DatePickerDialog(
                    context,
                    { _, year, month, day ->
                        onValueChange(String.format(java.util.Locale.US, "%04d-%02d-%02d", year, month + 1, day))
                    },
                    cal.get(Calendar.YEAR),
                    cal.get(Calendar.MONTH),
                    cal.get(Calendar.DAY_OF_MONTH)
                ).show()
            },
            enabled = enabled,
            modifier = Modifier.fillMaxWidth().height(48.dp),
            shape = RoundedCornerShape(10.dp),
            contentPadding = PaddingValues(horizontal = 12.dp),
            border = BorderStroke(1.dp, WwBorder),
            colors = ButtonDefaults.outlinedButtonColors(containerColor = Color.White, contentColor = WwTextPrimary)
        ) {
            Text(
                value.ifEmpty { "选择日期" },
                fontSize = 13.sp,
                color = if (value.isEmpty()) WwTextMuted else WwTextPrimary,
                modifier = Modifier.weight(1f),
                textAlign = TextAlign.Start
            )
            Text("📅", fontSize = 14.sp)
        }
    }
}

@Composable
internal fun WwSegmented(
    options: List<Pair<String, String>>,
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier
) {
    Row(
        modifier = modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        options.forEach { (v, label) ->
            val active = v == value
            Surface(
                color = if (active) WwPrimarySoft else WwBackgroundSoft,
                shape = RoundedCornerShape(10.dp),
                border = BorderStroke(1.dp, if (active) WwPrimary else Color.Transparent),
                modifier = Modifier
                    .clip(RoundedCornerShape(10.dp))
                    .clickable { onValueChange(v) }
            ) {
                Text(
                    label,
                    fontSize = 12.5.sp,
                    fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal,
                    color = if (active) WwPrimaryDark else WwTextSecondary,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                    maxLines = 1
                )
            }
        }
    }
}

@Composable
internal fun WwPill(text: String, background: Color = WwPrimarySoft, foreground: Color = WwPrimaryDark) {
    Surface(color = background, shape = RoundedCornerShape(50)) {
        Text(
            text,
            fontSize = 11.5.sp,
            fontWeight = FontWeight.SemiBold,
            color = foreground,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp)
        )
    }
}

@Composable
internal fun WwBlock(
    title: String? = null,
    modifier: Modifier = Modifier,
    background: Color = WwBackgroundSoft,
    content: @Composable ColumnScope.() -> Unit
) {
    Surface(
        color = background,
        shape = RoundedCornerShape(12.dp),
        modifier = modifier.fillMaxWidth()
    ) {
        Column(Modifier.padding(11.dp)) {
            if (!title.isNullOrEmpty()) {
                Text(title, fontSize = 12.5.sp, fontWeight = FontWeight.Bold, color = WwTextSecondary)
                Spacer(Modifier.height(5.dp))
            }
            content()
        }
    }
}

@Composable
internal fun WwSectionCard(title: String, content: @Composable ColumnScope.() -> Unit) {
    WwCard(padding = 16.dp) {
        Text(title, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
        Spacer(Modifier.height(8.dp))
        content()
    }
}

@Composable
internal fun WwSheet(
    title: String,
    onClose: () -> Unit,
    maxHeightFraction: Float = 0.9f,
    scrollState: androidx.compose.foundation.ScrollState = rememberScrollState(),
    content: @Composable ColumnScope.() -> Unit
) {
    Dialog(
        onDismissRequest = onClose,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)
    ) {
        BoxWithConstraints(
            modifier = Modifier.fillMaxSize(),
            contentAlignment = Alignment.BottomCenter
        ) {
            val sheetHeight = maxHeight * maxHeightFraction
            // 遮罩层：点击弹层外区域关闭（对齐 Web 端 .sheet-mask @click.self）。
            Box(
                Modifier
                    .fillMaxSize()
                    .clickable(
                        interactionSource = remember { MutableInteractionSource() },
                        indication = null,
                        onClick = onClose
                    )
            )
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(sheetHeight)
                    .navigationBarsPadding()
                    .clickable(
                        interactionSource = remember { MutableInteractionSource() },
                        indication = null,
                        onClick = {}
                    ),
                shape = RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp),
                color = Color.White,
                shadowElevation = 12.dp
            ) {
                Column(Modifier.fillMaxWidth().fillMaxSize()) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(start = 18.dp, end = 10.dp, top = 16.dp, bottom = 8.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary, modifier = Modifier.weight(1f))
                        Text(
                            "✕",
                            fontSize = 17.sp,
                            color = WwTextMuted,
                            modifier = Modifier
                                .clip(CircleShape)
                                .clickable(onClick = onClose)
                                .padding(8.dp)
                        )
                    }
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .weight(1f)
                            .verticalScroll(scrollState)
                            .padding(start = 18.dp, end = 18.dp, bottom = 18.dp),
                        content = content
                    )
                }
            }
        }
    }
}

@Composable
internal fun WwErrorText(text: String) {
    if (text.isNotEmpty()) {
        Text(text, color = WwDanger, fontSize = 12.5.sp, lineHeight = 18.sp, modifier = Modifier.padding(vertical = 4.dp))
    }
}

@Composable
internal fun WwHintText(text: String) {
    if (text.isNotEmpty()) {
        Text(text, color = WwTextMuted, fontSize = 12.sp, lineHeight = 17.sp, modifier = Modifier.padding(vertical = 3.dp))
    }
}

@Composable
internal fun WwActions(content: @Composable androidx.compose.foundation.layout.RowScope.() -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(top = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
        content = content
    )
}
