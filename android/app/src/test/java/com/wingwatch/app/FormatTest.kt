package com.wingwatch.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FormatTest {
    private fun expectIllegal(block: () -> Unit) {
        try {
            block()
            throw AssertionError("expected IllegalArgumentException")
        } catch (_: IllegalArgumentException) {
            // expected
        }
    }

    @Test
    fun formatDateAndCountdownAndTripDays() {
        assertEquals("2月14日", formatDate("2027-02-14"))
        assertEquals("2月14日", formatDate("2027-02-14T10:00:00Z"))
        assertEquals("未选", formatDate("", "未选"))
        assertEquals("未选", formatDate(null, "未选"))
        assertEquals("明天", formatDate("明天"))

        assertEquals("00:00", formatCountdown(0))
        assertEquals("00:59", formatCountdown(59))
        assertEquals("01:00", formatCountdown(60))
        assertEquals("02:05", formatCountdown(125))
        assertEquals("00:00", formatCountdown(-5))

        assertEquals("今天出发", tripDaysText(0))
        assertEquals("明天出发", tripDaysText(1))
        assertEquals("还有 5 天出发", tripDaysText(5))
    }

    @Test
    fun isoDateArithmeticHandlesMonthRolloverAndInvalidInput() {
        assertEquals("2027-02-17", addDaysIso("2027-02-14", 3))
        assertEquals("2027-03-02", addDaysIso("2027-02-27", 3))
        assertEquals("2027-02-11", addDaysIso("2027-02-14", -3))
        assertEquals("", addDaysIso("not-a-date", 1))

        assertEquals(3, diffDaysIso("2027-02-14", "2027-02-17"))
        assertEquals(-3, diffDaysIso("2027-02-17", "2027-02-14"))
        assertEquals(0, diffDaysIso("bad", "2027-02-17"))
        assertEquals(0, diffDaysIso("2027-02-14", "bad"))
    }

    @Test
    fun validUntilAndUtcDateConversionRoundTrip() {
        assertNull(validUntilToUtcIso(""))
        expectIllegal { validUntilToUtcIso("2020-01-01") }
        expectIllegal { validUntilToUtcIso("2027/02/14") }

        val utc = validUntilToUtcIso("2999-01-01")
        assertTrue(utc != null && Regex("^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z$").matches(utc))
        assertTrue(utc!!.endsWith(":59Z"))
        assertEquals("2999-01-01", localDateFromUtcIso(utc))

        assertEquals("", localDateFromUtcIso(null))
        assertEquals("", localDateFromUtcIso("   "))
        assertEquals("2027-02-14", localDateFromUtcIso("2027-02-14T10:00:00Z"))
        assertEquals("2027-02-14", localDateFromUtcIso("2027-02-14 10:00:00"))
        assertEquals("", localDateFromUtcIso("not-a-date"))
    }

    @Test
    fun statusBadgesAndLabelsCoverKnownAndUnknownStates() {
        assertEquals("待确认", orderStatusLabel("draft"))
        assertEquals("盯着中", orderStatusLabel("watching"))
        assertEquals("等你确认", orderStatusLabel("triggered"))
        assertEquals("处理中", orderStatusLabel("executing"))
        assertEquals("待付款", orderStatusLabel("awaiting_payment"))
        assertEquals("已订好", orderStatusLabel("executed"))
        assertEquals("已到期", orderStatusLabel("expired"))
        assertEquals("已取消", orderStatusLabel("cancelled"))
        assertEquals("custom", orderStatusLabel("custom"))

        assertEquals("等你确认", badgeLabel("pending"))
        assertEquals("已确认", badgeLabel("confirmed"))
        assertEquals("不要了", badgeLabel("rejected"))
        assertEquals("已锁价", badgeLabel("price_locked"))
        assertEquals("已付款", badgeLabel("payment_confirmed"))
        assertEquals("已清理数据", badgeLabel("data_deleted"))
        assertEquals("unknown", badgeLabel("unknown"))

        assertEquals("blue", badgeTone("watching"))
        assertEquals("blue", badgeTone("payment_confirmed"))
        assertEquals("amber", badgeTone("pending"))
        assertEquals("amber", badgeTone("payment_change_notice"))
        assertEquals("red", badgeTone("blocked"))
        assertEquals("", badgeTone("unknown"))
    }

    @Test
    fun conditionLabelsAndFormattedValuesMatchWebCopy() {
        assertEquals("航线", conditionLabel("route"))
        assertEquals("仅真实数据", conditionLabel("live_only"))
        assertEquals("custom_key", conditionLabel("custom_key"))

        assertEquals("—", formatConditionValue("time_pref", null))
        assertEquals("—", formatConditionValue("time_pref", ""))
        assertEquals("早班", formatConditionValue("time_pref", "早"))
        assertEquals("凌晨/红眼", formatConditionValue("time_pref", "红眼"))
        assertEquals("商务舱", formatConditionValue("cabin", "business"))
        assertEquals("只看直飞", formatConditionValue("direct_only", "true"))
        assertEquals("不限", formatConditionValue("direct_only", "false"))
        assertEquals("往返", formatConditionValue("round_trip", "1"))
        assertEquals("往返", formatConditionValue("round_trip", "true"))
        assertEquals("0", formatConditionValue("round_trip", "0"))
        assertEquals("是（真实飞猪数据）", formatConditionValue("live_only", "true"))
        assertEquals("2月14日", formatConditionValue("date", "2027-02-14"))
        assertEquals("MU5108、CA1234", formatConditionValue("flight_no", "MU5108,CA1234"))
        assertEquals("22:00 前到达", formatConditionValue("arrive_before", "22:00"))
        assertEquals("全程 ≤6 小时", formatConditionValue("max_duration_hours", "6"))
        assertEquals("免费托运 ≥20kg", formatConditionValue("min_checked_baggage_kg", "20"))
        assertEquals("要求", formatConditionValue("refundable", "true"))
        assertEquals("不限", formatConditionValue("changeable", "false"))
        assertEquals("经济舱特价档", formatConditionValue("fare_tier", "economy_discount"))
        assertEquals("2 人", formatConditionValue("adults", "2"))
        assertEquals("整单总预算", formatConditionValue("budget_scope", "total"))
        assertEquals("按张预算", formatConditionValue("budget_scope", "per_ticket"))
        assertEquals("高优先级", formatConditionValue("priority", "high"))
        assertEquals("普通", formatConditionValue("priority", "low"))
        assertEquals("国内", formatConditionValue("route_region", "domestic"))
        assertEquals("港澳", formatConditionValue("route_region", "hongkong_macau"))
        assertEquals("台湾", formatConditionValue("route_region", "taiwan"))
        assertEquals("国际", formatConditionValue("route_region", "international"))
        assertEquals("23 点", formatConditionValue("quiet_start", "23"))
        assertEquals("仅站内提醒", formatConditionValue("notify_external", "false"))
        assertEquals("允许站外提醒", formatConditionValue("notify_external", "true"))
        assertEquals("raw-value", formatConditionValue("unknown", "raw-value"))
    }

    @Test
    fun validatePaymentProofCoversOptionalFieldsAndInvalidInputs() {
        val empty = validatePaymentProof("", "", 960)
        assertNull(empty.orderNo)
        assertNull(empty.paidAmount)

        val orderOnly = validatePaymentProof(" FLIGGY20261222 ", "  ", 960)
        assertEquals("FLIGGY20261222", orderOnly.orderNo)
        assertNull(orderOnly.paidAmount)

        val amountOnly = validatePaymentProof("", "960", 960)
        assertNull(amountOnly.orderNo)
        assertEquals(960, amountOnly.paidAmount)

        expectIllegal { validatePaymentProof("bad no!", "900", 960) }
        expectIllegal { validatePaymentProof("FLIGGY20261222", "0", 960) }
        expectIllegal { validatePaymentProof("FLIGGY20261222", "9.5", 960) }
    }
}
