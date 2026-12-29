package com.wingwatch.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OrderFormLogicTest {
    private fun expectIllegal(block: () -> Unit) {
        try {
            block()
            throw AssertionError("expected IllegalArgumentException")
        } catch (_: IllegalArgumentException) {
            // expected
        }
    }

    @Test
    fun passengerMixDefaultsToSingleAdult() {
        val mix = passengerMixOf("", "", "")
        assertEquals(1, mix.adults)
        assertEquals(0, mix.children)
        assertEquals(0, mix.infants)
        assertEquals(1, mix.seats)
        assertFalse(mix.active)

        val family = passengerMixOf("2", "1", "1")
        assertEquals(3, family.seats)
        assertTrue(family.active)
    }

    @Test
    fun passengerMixRejectsInvalidCounts() {
        expectIllegal { passengerMixOf("0", "0", "0") }
        expectIllegal { passengerMixOf("abc", "0", "0") }
        expectIllegal { passengerMixOf("1", "100", "0") }
        expectIllegal { passengerMixOf("1", "0", "2") }
        expectIllegal { passengerMixOf("99", "1", "0") }

        val fallback = safePassengerMix("1", "0", "2")
        assertFalse(fallback.active)
        assertEquals(1, fallback.seats)
    }

    @Test
    fun emptyCreateFormUsesRelativeDatesAndTwoLegs() {
        val today = todayIso()
        val form = emptyCreateForm()
        assertEquals("oneway", form.tripType)
        assertEquals(addDaysIso(today, 2), form.date)
        assertEquals(addDaysIso(today, 1), form.dateStart)
        assertEquals(addDaysIso(today, 7), form.dateEnd)
        assertEquals(addDaysIso(form.date, 3), form.backDate)
        assertEquals(addDaysIso(form.date, 3), form.backDateStart)
        assertEquals(addDaysIso(form.date, 5), form.backDateEnd)
        assertEquals(2, form.legs.size)
        assertEquals(addDaysIso(today, 2), form.legs[0].date)
        assertEquals(addDaysIso(today, 5), form.legs[1].date)
        assertEquals(addDaysIso(today, 7), form.validUntil)
        assertEquals("1", form.quantity)
        assertEquals("assist", form.aiAutonomy)
        assertEquals("single", form.dateMode)
    }

    @Test
    fun buildCreateSummaryDescribesSingleTripPreferences() {
        val summary = buildCreateSummary(
            CreateOrderForm(
                origin = "福州",
                destination = "成都",
                date = "2027-02-14",
                budget = "800",
                quantity = "2",
                timePref = "早",
                directOnly = true,
                cabin = "economy",
                airline = "厦航",
                flightNo = "mf1234",
                arriveBefore = "22:00",
                maxDurationHours = "6",
                minBaggageKg = "20",
                refundable = true,
                changeable = true,
                fareTier = "economy_discount",
                quietStart = "23",
                quietEnd = "7",
                notifyExternal = false,
                priorityHigh = true
            )
        )
        assertTrue(summary.contains("福州 → 成都"))
        assertTrue(summary.contains("2月14日"))
        assertTrue(summary.contains("早班"))
        assertTrue(summary.contains("只看直飞"))
        assertTrue(summary.contains("经济舱"))
        assertTrue(summary.contains("厦航"))
        assertTrue(summary.contains("MF1234"))
        assertTrue(summary.contains("22:00 前到达"))
        assertTrue(summary.contains("全程≤6小时"))
        assertTrue(summary.contains("需托运20kg"))
        assertTrue(summary.contains("可退票"))
        assertTrue(summary.contains("可改签"))
        assertTrue(summary.contains("经济舱特价档"))
        assertTrue(summary.contains("免打扰 23–7 点"))
        assertTrue(summary.contains("仅站内提醒"))
        assertTrue(summary.contains("高优先级巡检"))
        assertTrue(summary.contains("2 张"))
        assertTrue(summary.contains("预算 ¥800/张"))
    }

    @Test
    fun buildCreateSummaryUsesTotalBudgetForPassengerMix() {
        val summary = buildCreateSummary(
            CreateOrderForm(
                origin = "福州",
                destination = "成都",
                date = "2027-02-14",
                budget = "3000",
                quantity = "1",
                adults = "2",
                children = "1"
            )
        )
        assertTrue(summary.contains("2成人+1儿童"))
        assertTrue(summary.contains("3 张"))
        assertTrue(summary.contains("总预算 ¥3000"))
        assertFalse(summary.contains("预算 ¥3000/张"))

        val unlimited = buildCreateSummary(
            CreateOrderForm(origin = "福州", destination = "成都", date = "2027-02-14", adults = "2")
        )
        assertTrue(unlimited.contains("整单不限预算"))
    }

    @Test
    fun buildCreateSummaryCoversFallbacksAndDateWindows() {
        val bare = buildCreateSummary(CreateOrderForm(date = "", budget = "", quantity = ""))
        assertTrue(bare.contains("出发地 → 目的地"))
        assertTrue(bare.contains("未选日期"))
        assertTrue(bare.contains("不限预算"))
        assertTrue(bare.contains("— 张"))

        val window = buildCreateSummary(
            CreateOrderForm(
                origin = "福州",
                destination = "成都",
                dateMode = "window",
                dateStart = "2027-02-01",
                dateEnd = "2027-02-05"
            )
        )
        assertTrue(window.contains("2月1日 至 2月5日 任一天"))

        val roundtripWindow = buildCreateSummary(
            CreateOrderForm(
                origin = "福州",
                destination = "成都",
                tripType = "roundtrip",
                roundtripWindow = true,
                dateStart = "2027-02-01",
                dateEnd = "2027-02-05",
                backDateStart = "2027-02-10",
                backDateEnd = "2027-02-14"
            )
        )
        assertTrue(roundtripWindow.contains("往返"))
        assertTrue(roundtripWindow.contains("去 2月1日–2月5日 任一天"))
        assertTrue(roundtripWindow.contains("回 2月10日–2月14日 任一天"))

        val roundtripFixed = buildCreateSummary(
            CreateOrderForm(
                origin = "福州",
                destination = "成都",
                tripType = "roundtrip",
                date = "2027-02-14",
                backDate = "2027-02-20"
            )
        )
        assertTrue(roundtripFixed.contains("去 2月14日"))
        assertTrue(roundtripFixed.contains("回 2月20日"))
    }

    @Test
    fun buildCreateSummaryDescribesMulticityLegs() {
        val form = CreateOrderForm(
            tripType = "multicity",
            budget = "5000",
            legs = listOf(
                CreateLeg(origin = "福州", destination = "成都", date = "2027-02-14", budget = "800", quantity = "2"),
                CreateLeg(origin = "成都", destination = "北京", date = "2027-02-18", quantity = "1")
            )
        )
        val summary = buildCreateSummary(form)
        assertTrue(summary.contains("第1程 福州→成都 2月14日"))
        assertTrue(summary.contains("¥800"))
        assertTrue(summary.contains("2张"))
        assertTrue(summary.contains("第2程 成都→北京 2月18日"))
        assertTrue(summary.contains("1张"))
        assertTrue(summary.contains("默认预算 ¥5000/张"))

        val noBudget = buildCreateSummary(form.copy(budget = ""))
        assertTrue(noBudget.contains("每程默认不限预算"))
    }

    @Test
    fun parseBudgetQuantityAndFlightNumbersValidateInputs() {
        assertEquals(null, parseBudget(""))
        assertEquals(null, parseBudget("   "))
        assertEquals(800, parseBudget(" 800 "))
        expectIllegal { parseBudget("0") }
        expectIllegal { parseBudget("-5") }
        expectIllegal { parseBudget("abc") }
        expectIllegal { parseBudget("10000001") }

        assertEquals(1, parseQuantity("1"))
        assertEquals(99, parseQuantity(" 99 "))
        expectIllegal { parseQuantity("0") }
        expectIllegal { parseQuantity("100") }
        expectIllegal { parseQuantity("x") }

        assertEquals(
            listOf("MU5108", "CA1234", "CZ5678", "MF8888"),
            parseFlightNos("mu5108, ca1234，CZ5678  mf8888")
        )
        assertTrue(parseFlightNos("  ").isEmpty())
        expectIllegal { parseFlightNos("bad") }
        expectIllegal { parseFlightNos("MU51") }
        expectIllegal { parseFlightNos("MU510812") }
    }
}
