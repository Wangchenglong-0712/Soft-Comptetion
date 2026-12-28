package com.wingwatch.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LogicTest {
    @Test
    fun validatePaymentProofAcceptsPriceDifferenceForReceiptRecording() {
        val body = validatePaymentProof("FLIGGY20261222", "900", 960)
        assertEquals("FLIGGY20261222", body.orderNo)
        assertEquals(900, body.paidAmount)
    }

    @Test
    fun validatePaymentProofRejectsMalformedInputs() {
        try {
            validatePaymentProof("bad no!", "", 960)
            throw AssertionError("expected invalid order number to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        try {
            validatePaymentProof("", "1.5", 960)
            throw AssertionError("expected non-integer amount to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        val empty = validatePaymentProof("", "", 960)
        assertNull(empty.orderNo)
        assertNull(empty.paidAmount)
    }

    @Test
    fun formatHelpersStayStable() {
        assertEquals("02:05", formatCountdown(125))
        assertEquals("00:00", formatCountdown(-3))
        assertEquals("2月14日", formatDate("2027-02-14"))
        assertTrue(orderStatusLabel("awaiting_payment").contains("待付款"))
    }

    @Test
    fun backgroundSyncBaselineMarksExistingWithoutAlerts() {
        val cards = listOf(
            CardSnapshot(id = 11, orderId = 1, status = "pending", title = "旧决策卡"),
            CardSnapshot(id = 12, orderId = 2, status = "confirmed", title = "已确认")
        )
        val orders = listOf(
            OrderSnapshot(id = 1, status = "awaiting_payment", target = "旧待付款"),
            OrderSnapshot(id = 2, status = "watching", target = "蹲守中")
        )
        val decision = BackgroundSyncLogic.plan(
            cards, orders, emptySet(), emptySet(), baseline = true
        )
        assertTrue(decision.alerts.isEmpty())
        assertEquals(setOf(11L, 12L), decision.seenCards)
        assertEquals(setOf(1L), decision.seenPayments)
        // 第二次同步（baseline=false）同一批数据不应重复提示
        val again = BackgroundSyncLogic.plan(
            cards, orders, decision.seenCards, decision.seenPayments, baseline = false
        )
        assertTrue(again.alerts.isEmpty())
    }

    @Test
    fun backgroundSyncEmitsOnlyNewPendingCardsAndAwaitingPaymentOrders() {
        val decision = BackgroundSyncLogic.plan(
            cards = listOf(
                CardSnapshot(id = 21, orderId = 5, status = "pending", title = "福州-成都降价"),
                CardSnapshot(id = 22, orderId = 5, status = "rejected", title = "已拒绝")
            ),
            orders = listOf(
                OrderSnapshot(id = 5, status = "awaiting_payment", target = "福州-成都"),
                OrderSnapshot(id = 6, status = "watching", target = "继续蹲")
            ),
            seenCards = setOf(20L),
            seenPayments = emptySet(),
            baseline = false
        )
        assertEquals(2, decision.alerts.size)
        val cardAlert = decision.alerts.first { it.kind == "card" }
        assertEquals(21L, cardAlert.cardId)
        assertEquals(5L, cardAlert.orderId)
        assertEquals("福州-成都降价", cardAlert.body)
        val payAlert = decision.alerts.first { it.kind == "payment" }
        assertEquals(5L, payAlert.orderId)
        assertTrue(payAlert.body.contains("已锁定意向价"))
        assertTrue(decision.seenCards.containsAll(listOf(20L, 21L, 22L)))
        assertEquals(setOf(5L), decision.seenPayments)
        // 重复同步不重复提醒
        val repeat = BackgroundSyncLogic.plan(
            cards = listOf(CardSnapshot(21, 5, "pending", "福州-成都降价")),
            orders = listOf(OrderSnapshot(5, "awaiting_payment", "福州-成都")),
            seenCards = decision.seenCards,
            seenPayments = decision.seenPayments,
            baseline = false
        )
        assertTrue(repeat.alerts.isEmpty())
    }

    @Test
    fun createOrderFormDefaultsToAssistAutonomyAndAllowsAdvise() {
        assertEquals("assist", CreateOrderForm().aiAutonomy)
        assertEquals("advise", CreateOrderForm(aiAutonomy = "advise").aiAutonomy)
    }

    @Test
    fun normalizeServerUrlRequiresHttpsForPublicHosts() {
        assertEquals(
            "https://wingwatch.example.com",
            ServerDiscovery.normalizeServerUrl("wingwatch.example.com/")
        )
        try {
            ServerDiscovery.normalizeServerUrl("http://wingwatch.example.com")
            throw AssertionError("public http URL must be rejected")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        assertEquals(
            "http://192.168.1.20:8000",
            ServerDiscovery.normalizeServerUrl("http://192.168.1.20:8000/")
        )
        assertEquals(
            "http://10.0.2.2:8000",
            ServerDiscovery.normalizeServerUrl("10.0.2.2:8000")
        )
        assertFalse(ServerDiscovery.isPrivateOrLocalHost("8.8.8.8"))
        assertTrue(ServerDiscovery.isPrivateOrLocalHost("172.20.1.5"))
    }
}
